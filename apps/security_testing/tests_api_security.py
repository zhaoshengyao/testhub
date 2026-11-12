# -*- coding: utf-8 -*-
"""S4 接口安全测试单元测试（方案 §6 T2 验收）。

约束（与 ``tests.py`` 同哲学）：**不联网、不起靶站、不依赖外部工具**。
- 变体生成 / 判定引擎是纯函数 → 直接断言输入输出，穷举边界；
- 一次完整的 ``run_api_security_scan`` 只把 ``ApiExecutionEngine.send_request``
  换成"按请求参数返回预设响应"的假实现，``render_request`` /
  ``build_response_payload`` 仍走**真实代码** —— 于是 base_url 拼接、body
  渲染、证据包构造都被真实覆盖，而网络被彻底切断。

⚠️ 本文件首要目的是守住三类**静默失效**：
1. 生产环境硬拦截失效（风险 S4-2，等级高）→ ``ProductionGuardTests``；
2. 请求全部失败却报"无漏洞"（09-11 教训）→ ``ApiSecurityScanTests.test_all_sends_failed_reports_failed``；
3. 变体上限静默截断 → ``ApiSecurityScanTests.test_variant_cap_is_reported``。
"""
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from apps.api_testing.execution_engine import ApiExecutionEngine
from apps.api_testing.models import ApiCollection, ApiRequest
from apps.projects.models import Project, ProjectEnvironment

from .api_security import (
    CATEGORY_CWE,
    MAX_VARIANTS_PER_RUN,
    build_evidence,
    generate_variants,
    judge_response,
    needs_baseline,
    normalize_headers,
    render_payload,
    should_suppress_by_baseline,
)
from .models import SEVERITY_CHOICES, ApiSecurityRule, Finding, ScanRun, ScanTask

User = get_user_model()

ALL_CATEGORIES = [c[0] for c in ApiSecurityRule.CATEGORY_CHOICES]


# --------------------------------------------------------------------------- #
# 测试替身
# --------------------------------------------------------------------------- #

class _FakeResponse:
    """最小化的 ``requests.Response`` 替身：``build_response_payload`` 只用到这几个属性。"""

    def __init__(self, status_code=200, body='', json_data=None, content_type='application/json'):
        self.status_code = status_code
        self.headers = {'Content-Type': content_type}
        self.text = body
        self._json = json_data

    def json(self):
        if self._json is None:
            raise ValueError('No JSON object could be decoded')
        return self._json


class _ScriptedSender:
    """``ApiExecutionEngine.send_request`` 的假实现。

    刻意用**可调用对象**而不是函数：``mock.patch.object`` 把类属性换成普通对象后
    不会发生描述符绑定，于是它只收到 ``request_kwargs`` 一个参数，不必写 ``self``。
    """

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, request_kwargs):
        self.calls.append(request_kwargs)
        result = self.handler(request_kwargs)
        if isinstance(result, Exception):
            raise result
        return result, 8.0


def _patch_send(sender):
    return mock.patch.object(ApiExecutionEngine, 'send_request', sender)


# --------------------------------------------------------------------------- #
# 变体生成（纯函数）
# --------------------------------------------------------------------------- #

class VariantGenerationTests(SimpleTestCase):

    def test_normalize_headers_supports_dict_and_list(self):
        self.assertEqual(normalize_headers({'A': 1}), {'A': '1'})
        self.assertEqual(
            normalize_headers([
                {'key': 'A', 'value': '1', 'enabled': True},
                {'key': 'B', 'value': '2', 'enabled': False},
                {'value': 'no-key'},
            ]),
            {'A': '1'},
        )
        self.assertEqual(normalize_headers(None), {})

    def test_render_payload_substitutes_param(self):
        self.assertEqual(render_payload("1' AND {{param}}=1--", 'uid'), "1' AND uid=1--")
        self.assertEqual(render_payload('plain', 'uid'), 'plain')
        self.assertEqual(render_payload('', 'uid'), '')

    def test_param_categories_inject_every_param_key(self):
        api_request = {'method': 'GET', 'url': 'http://x/api', 'params': {'a': '1', 'b': '2'}}
        rule = {'category': 'sqli', 'payload_template': 'P'}
        variants = generate_variants(api_request, rule)
        self.assertEqual(len(variants), 2)
        self.assertEqual({v['location'] for v in variants}, {'params.a', 'params.b'})
        for v in variants:
            self.assertEqual(v['overrides']['params'][v['injection']['key']], 'P')

    def test_param_categories_inject_body_top_level_keys(self):
        api_request = {
            'method': 'POST', 'url': 'http://x/api', 'params': {},
            'body': {'type': 'json', 'data': {'user': 'u', 'pwd': 'p'}},
        }
        variants = generate_variants(api_request, {'category': 'xss', 'payload_template': '<x>'})
        self.assertEqual({v['location'] for v in variants}, {'body.user', 'body.pwd'})
        payload = variants[0]['overrides']['body']
        # body 的其它键（type）必须保留，否则 render_body 会退化成无 body
        self.assertEqual(payload['type'], 'json')
        self.assertIn('<x>', list(payload['data'].values()))

    def test_raw_body_is_not_injected(self):
        api_request = {
            'method': 'POST', 'url': 'http://x', 'params': {},
            'body': {'type': 'raw', 'data': 'raw-text'},
        }
        self.assertEqual(generate_variants(api_request, {'category': 'sqli'}), [])

    def test_path_traversal_uses_param_generator(self):
        api_request = {'method': 'GET', 'url': 'http://x', 'params': {'file': 'a.txt'}}
        variants = generate_variants(
            api_request, {'category': 'path_traversal', 'payload_template': '../../etc/passwd'}
        )
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]['overrides']['params']['file'], '../../etc/passwd')

    def test_idor_replaces_each_numeric_segment(self):
        api_request = {'method': 'GET', 'url': 'http://x/api/users/12/orders/34'}
        variants = generate_variants(
            api_request, {'category': 'idor', 'payload_template': '1,999'}
        )
        # 2 个数字段 × 2 个候选值，且每次只替换其中一个段
        self.assertEqual(
            sorted(v['overrides']['url'] for v in variants),
            [
                'http://x/api/users/1/orders/34',
                'http://x/api/users/12/orders/1',
                'http://x/api/users/12/orders/999',
                'http://x/api/users/999/orders/34',
            ],
        )

    def test_idor_skips_candidate_equal_to_original(self):
        api_request = {'method': 'GET', 'url': 'http://x/api/users/1'}
        variants = generate_variants(api_request, {'category': 'idor', 'payload_template': '1'})
        # 换成同一个 ID 等于什么都没做，不应产生变体
        self.assertEqual(variants, [])

    def test_idor_without_numeric_segment_yields_nothing(self):
        api_request = {'method': 'GET', 'url': 'http://x/api/users/me'}
        self.assertEqual(
            generate_variants(api_request, {'category': 'idor', 'payload_template': '1'}), []
        )

    def test_idor_does_not_treat_host_port_as_id(self):
        api_request = {'method': 'GET', 'url': 'http://127.0.0.1:8000/api/ping'}
        self.assertEqual(
            generate_variants(api_request, {'category': 'idor', 'payload_template': '1'}), []
        )

    def test_unauth_strips_each_credential_header(self):
        api_request = {
            'method': 'GET', 'url': 'http://x', 'params': {},
            'headers': {'Authorization': 'Bearer t', 'Cookie': 'a=1', 'X-Custom': 'keep'},
        }
        variants = generate_variants(api_request, {'category': 'unauth'})
        stripped = [v['overrides']['headers'] for v in variants]
        # 逐个剥离（2 个）+ 全剥离（1 个）
        self.assertEqual(len(variants), 3)
        self.assertIn({'Cookie': 'a=1', 'X-Custom': 'keep'}, stripped)
        self.assertIn({'Authorization': 'Bearer t', 'X-Custom': 'keep'}, stripped)
        self.assertIn({'X-Custom': 'keep'}, stripped)

    def test_unauth_without_credential_headers_still_probes_once(self):
        api_request = {'method': 'GET', 'url': 'http://x', 'params': {}, 'headers': {}}
        variants = generate_variants(api_request, {'category': 'unauth'})
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]['overrides'], {})

    def test_sensitive_leak_is_passive(self):
        api_request = {'method': 'GET', 'url': 'http://x', 'params': {'a': '1'}}
        variants = generate_variants(api_request, {'category': 'sensitive_leak'})
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]['overrides'], {})
        self.assertEqual(variants[0]['location'], 'response')

    def test_unknown_category_returns_nothing(self):
        self.assertEqual(generate_variants({'url': 'http://x'}, {'category': 'nope'}), [])
        self.assertEqual(generate_variants({'url': 'http://x'}, {}), [])

    def test_limit_is_applied(self):
        api_request = {
            'method': 'GET', 'url': 'http://x',
            'params': {f'p{i}': 'v' for i in range(10)},
        }
        self.assertEqual(
            len(generate_variants(api_request, {'category': 'sqli'}, limit=3)), 3
        )
        self.assertEqual(
            len(generate_variants(api_request, {'category': 'sqli'}, limit=0)), 0
        )

    def test_every_category_has_a_generator(self):
        """7 个类别都必须能生成变体，否则规则库里会出现"永远不执行"的死规则。"""
        api_request = {
            'method': 'POST', 'url': 'http://x/api/users/3',
            'params': {'a': '1'}, 'headers': {'Authorization': 't'},
            'body': {'type': 'json', 'data': {'b': '2'}},
        }
        for category in ALL_CATEGORIES:
            with self.subTest(category=category):
                variants = generate_variants(
                    api_request, {'category': category, 'payload_template': '1'}
                )
                self.assertTrue(variants, f'{category} 未生成任何变体')


# --------------------------------------------------------------------------- #
# 判定引擎（纯函数）
# --------------------------------------------------------------------------- #

class MatcherJudgeTests(SimpleTestCase):

    def test_regex_hit_and_miss(self):
        hit, _ = judge_response('sqli', {'type': 'regex', 'expr': 'ORA-'}, status_code=200,
                                body='error ORA-00933 occurred')
        self.assertTrue(hit)
        hit, _ = judge_response('sqli', {'type': 'regex', 'expr': 'ORA-'}, status_code=200,
                                body='all good')
        self.assertFalse(hit)

    def test_regex_is_case_insensitive(self):
        hit, _ = judge_response('sqli', {'type': 'regex', 'expr': 'ora-'},
                                status_code=200, body='ORA-00933')
        self.assertTrue(hit)

    def test_expect_false_inverts_hit(self):
        """expect=false 用于"响应不应包含 X"这类反向规则。"""
        matcher = {'type': 'regex', 'expr': 'Traceback', 'expect': False}
        hit, _ = judge_response('sensitive_leak', matcher, status_code=200,
                                body='Traceback (most recent call last)')
        self.assertFalse(hit)
        hit, _ = judge_response('sensitive_leak', matcher, status_code=200, body='fine')
        self.assertTrue(hit)

    def test_invalid_regex_does_not_raise(self):
        hit, reason = judge_response('sqli', {'type': 'regex', 'expr': '(['},
                                     status_code=200, body='x')
        self.assertFalse(hit)
        self.assertTrue(reason)

    def test_status_matcher(self):
        hit, _ = judge_response('idor', {'type': 'status', 'expr': '200'}, status_code=200)
        self.assertTrue(hit)
        hit, _ = judge_response('idor', {'type': 'status', 'expr': '200'}, status_code=403)
        self.assertFalse(hit)

    def test_status_matcher_with_bad_expr(self):
        hit, reason = judge_response('idor', {'type': 'status', 'expr': 'abc'}, status_code=200)
        self.assertFalse(hit)
        self.assertIn('不是整数', reason)

    def test_jsonpath_matcher_nested_and_index(self):
        body = {'data': {'items': [{'id': 7}]}}
        hit, _ = judge_response('sensitive_leak', {'type': 'jsonpath', 'expr': 'data.items.0.id'},
                                status_code=200, json_body=body)
        self.assertTrue(hit)
        hit, _ = judge_response('sensitive_leak', {'type': 'jsonpath', 'expr': '$.data.missing'},
                                status_code=200, json_body=body)
        self.assertFalse(hit)

    def test_jsonpath_empty_value_is_not_a_hit(self):
        hit, _ = judge_response('sensitive_leak', {'type': 'jsonpath', 'expr': 'token'},
                                status_code=200, json_body={'token': {}})
        self.assertFalse(hit)

    def test_unknown_matcher_type(self):
        hit, reason = judge_response('sqli', {'type': 'magic', 'expr': 'x'}, status_code=200)
        self.assertFalse(hit)
        self.assertIn('未知', reason)

    def test_builtin_unauth(self):
        hit, _ = judge_response('unauth', {}, status_code=200, body='{"secret": 1}')
        self.assertTrue(hit)
        hit, _ = judge_response('unauth', {}, status_code=401, body='unauthorized')
        self.assertFalse(hit)
        # 2xx 但空响应体不算证据
        hit, _ = judge_response('unauth', {}, status_code=204, body='')
        self.assertFalse(hit)

    def test_builtin_sqli_signature(self):
        hit, reason = judge_response(
            'sqli', {}, status_code=500,
            body='<b>Warning</b>: You have an error in your SQL syntax',
        )
        self.assertTrue(hit)
        self.assertIn('报错特征', reason)

    def test_builtin_cmdi_signature(self):
        hit, _ = judge_response('cmdi', {}, status_code=200, body='uid=0(root) gid=0(root)')
        self.assertTrue(hit)

    def test_builtin_categories_without_rule_do_not_hit(self):
        """xss / path_traversal / idor 无内置判定 —— 缺 matcher 时**不猜**。"""
        for category in ('xss', 'path_traversal', 'idor'):
            with self.subTest(category=category):
                hit, reason = judge_response(category, {}, status_code=200, body='anything')
                self.assertFalse(hit)
                self.assertIn('无内置判定', reason)

    def test_generic_error_word_alone_is_not_sqli(self):
        """通用 'error' 不算 SQL 报错 —— 否则任何 4xx JSON 都会误报。"""
        hit, _ = judge_response('sqli', {}, status_code=400, body='{"error": "invalid param"}')
        self.assertFalse(hit)


class BaselineSuppressionTests(SimpleTestCase):

    def test_identical_response_is_suppressed_for_injection_categories(self):
        baseline = {'status_code': 200, 'body': 'db error: syntax'}
        for category in ('sqli', 'xss', 'path_traversal', 'cmdi'):
            with self.subTest(category=category):
                self.assertTrue(
                    should_suppress_by_baseline(category, 200, 'db error: syntax', baseline)
                )

    def test_changed_response_is_not_suppressed(self):
        baseline = {'status_code': 200, 'body': 'ok'}
        self.assertFalse(should_suppress_by_baseline('sqli', 500, 'db error', baseline))

    def test_status_change_alone_is_enough_to_keep(self):
        baseline = {'status_code': 200, 'body': 'same'}
        self.assertFalse(should_suppress_by_baseline('sqli', 500, 'same', baseline))

    def test_non_injection_categories_are_never_suppressed(self):
        """unauth / idor / sensitive_leak 的命中条件本身就是"响应无差别"，抑制=漏报。"""
        baseline = {'status_code': 200, 'body': 'same'}
        for category in ('unauth', 'idor', 'sensitive_leak'):
            with self.subTest(category=category):
                self.assertFalse(should_suppress_by_baseline(category, 200, 'same', baseline))

    def test_missing_baseline_never_suppresses(self):
        self.assertFalse(should_suppress_by_baseline('sqli', 200, 'x', None))
        self.assertFalse(should_suppress_by_baseline('sqli', 200, 'x', {}))

    def test_needs_baseline(self):
        self.assertTrue(needs_baseline(['sqli']))
        self.assertTrue(needs_baseline(['unauth']))
        self.assertFalse(needs_baseline(['sensitive_leak']))
        self.assertFalse(needs_baseline([]))


class EvidenceTests(SimpleTestCase):

    def test_body_is_truncated_to_4096(self):
        evidence = build_evidence(
            method='GET', url='http://x', headers={}, params={}, body=None,
            status_code=200, response_body='A' * 10000,
            category='sqli', rule_id=1,
        )
        self.assertEqual(len(evidence['response']['body']), 4096)
        self.assertEqual(evidence['category'], 'sqli')
        self.assertEqual(evidence['rule_id'], 1)

    def test_cwe_map_covers_all_categories(self):
        for category in ALL_CATEGORIES:
            with self.subTest(category=category):
                self.assertIn(category, CATEGORY_CWE)

    def test_max_variants_constant_is_sane(self):
        self.assertEqual(MAX_VARIANTS_PER_RUN, 500)


# --------------------------------------------------------------------------- #
# 规则加载
# --------------------------------------------------------------------------- #

class RuleLoadingTests(APITestCase):

    def setUp(self):
        self.owner = User.objects.create_user(username='s4_rule_owner', password='x')
        self.project = Project.objects.create(name='s4-rules', owner=self.owner)
        self.other_project = Project.objects.create(name='s4-rules-other', owner=self.owner)
        self.task = ScanTask.objects.create(
            project=self.project, name='t', target_type=ScanTask.TARGET_API,
        )
        self.run = ScanRun.objects.create(
            task=self.task, project=self.project, config_snapshot={'target_type': 'api'},
        )

    def _load(self, cfg):
        from .services import load_api_rules
        return load_api_rules(self.run, cfg)

    def test_builtin_and_project_rules_are_loaded_dangerous_excluded(self):
        ApiSecurityRule.objects.create(
            project=self.project, category='xss', name='自定义', payload_template='x',
        )
        ApiSecurityRule.objects.create(
            project=self.other_project, category='xss', name='他人的', payload_template='x',
        )
        rules, skipped, error = self._load({})
        self.assertEqual(error, '')
        names = {r.name for r in rules}
        self.assertIn('自定义', names)
        self.assertNotIn('他人的', names)
        # 内置 cmdi 是 dangerous，默认应被剔除并如实报出
        self.assertTrue(any('命令注入' in n for n in skipped))
        self.assertFalse(any(r.risk_level == ApiSecurityRule.RISK_DANGEROUS for r in rules))

    def test_allow_dangerous_keeps_them(self):
        rules, skipped, _ = self._load({'allow_dangerous': True})
        self.assertEqual(skipped, [])
        self.assertTrue(any(r.risk_level == ApiSecurityRule.RISK_DANGEROUS for r in rules))

    def test_rule_ids_filter(self):
        rule = ApiSecurityRule.objects.create(
            project=self.project, category='xss', name='只用这条', payload_template='x',
        )
        rules, _, error = self._load({'rule_ids': [rule.id]})
        self.assertEqual(error, '')
        self.assertEqual([r.id for r in rules], [rule.id])

    def test_inactive_rules_are_ignored(self):
        ApiSecurityRule.objects.create(
            project=self.project, category='xss', name='停用', payload_template='x', is_active=False,
        )
        rules, _, _ = self._load({})
        self.assertNotIn('停用', {r.name for r in rules})

    def test_only_dangerous_selected_reports_actionable_error(self):
        rule = ApiSecurityRule.objects.create(
            project=self.project, category='cmdi', name='危险规则',
            payload_template='; id', risk_level=ApiSecurityRule.RISK_DANGEROUS,
        )
        rules, skipped, error = self._load({'rule_ids': [rule.id]})
        self.assertEqual(rules, [])
        self.assertEqual(skipped, ['危险规则'])
        self.assertIn('允许危险规则', error)

    def test_builtin_idor_payload_can_actually_replace_id(self):
        """内置 IDOR 规则的 payload 必须真能替换掉 ID 原值，否则规则**静默失效**。

        回归背景（E2E 发现）：payload 曾是单值 ``'1'``，而 ``_idor_variants`` 会跳过
        "与原值相同"的候选（没换 ID 就不可能发现越权），于是 ``/users/1`` 这类接口
        一个变体都生成不出来 —— 规则在列表里显示"已启用"，实际永远不执行，
        用户会以为"测过了、没越权"。
        """
        rule = ApiSecurityRule.objects.filter(is_builtin=True, category='idor').first()
        self.assertIsNotNone(rule, '内置 IDOR 规则缺失')
        candidates = [c.strip() for c in rule.payload_template.split(',') if c.strip()]
        self.assertGreaterEqual(
            len(candidates), 2,
            f'IDOR payload 只有单值，规则会静默失效: {rule.payload_template!r}',
        )
        variants = generate_variants(
            {'method': 'GET', 'url': '/users/1'},
            {'category': 'idor', 'payload_template': rule.payload_template},
        )
        self.assertTrue(variants, '内置 IDOR 规则对 /users/1 生成不出任何变体（规则失效）')
        self.assertTrue(
            any('999' in str(v.get('overrides', {}).get('url')) for v in variants),
            'IDOR 变体没有真正替换 ID 值',
        )


# --------------------------------------------------------------------------- #
# 执行编排（假 HTTP）
# --------------------------------------------------------------------------- #

@override_settings(TASK_RUNS_ROOT=tempfile.mkdtemp(prefix='testhub_s4_'))
class ApiSecurityScanTests(APITestCase):

    def setUp(self):
        self.owner = User.objects.create_user(username='s4_scan_owner', password='x')
        self.project = Project.objects.create(name='s4-scan', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://127.0.0.1:8000',
        )
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.api_request = ApiRequest.objects.create(
            collection=self.collection, name='搜索接口', method='GET',
            url='/api/search', params={'q': '1'}, headers={}, created_by=self.owner,
        )
        self.task = ScanTask.objects.create(
            project=self.project, name='接口安全任务',
            target_type=ScanTask.TARGET_API, environment=self.env,
        )

    def _make_run(self, **overrides):
        cfg = {
            'target_type': 'api',
            'engines': ['api_security'],
            'api_request_ids': [self.api_request.id],
            'environment_id': self.env.id,
            'delay': 0,
            'compare_baseline': True,
            'allow_dangerous': False,
            'allow_production': False,
        }
        cfg.update(overrides)
        return ScanRun.objects.create(
            task=self.task, project=self.project, config_snapshot=cfg, created_by=self.owner,
        )

    def _run(self, run=None, handler=None):
        from .services import run_api_security_scan

        sender = _ScriptedSender(handler or (lambda kwargs: _FakeResponse(200, 'ok')))
        with _patch_send(sender) as _m:
            result = run_api_security_scan(run or self._make_run_())
        return result, sender

    def _make_run_(self):
        return self._make_run()

    def _sqli_rule(self):
        return ApiSecurityRule.objects.get(category='sqli', name__startswith='SQL 注入 · 单引号闭合')

    # --- 正常路径 ---

    def test_dispatch_from_run_scan_for_api_target(self):
        """``run_scan`` 必须把 api 目标分派到接口安全分支。"""
        from . import services

        run = self._make_run()
        with mock.patch.object(services, 'run_api_security_scan', return_value={'status': 'success'}) as m:
            services.run_scan(run)
        m.assert_called_once()

    def test_non_api_target_is_not_dispatched(self):
        from . import services

        run = self._make_run(target_type='code', engines=[])
        result = services.run_scan(run)
        # 仍走原分支：无引擎 → 失败（行为未变）
        self.assertEqual(result['status'], 'failed')
        self.assertIn('未指定任何扫描引擎', result['error'])

    def test_sqli_hit_lands_finding_and_counts(self):
        run = self._make_run(rule_ids=[self._sqli_rule().id])

        def handler(kwargs):
            injected = (kwargs.get('params') or {}).get('q') != '1'
            if injected:
                return _FakeResponse(500, 'You have an error in your SQL syntax near')
            return _FakeResponse(200, '{"ok": true}')

        result, sender = self._run(run, handler)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['engine_status']['api_security'], 'ok')
        self.assertEqual(result['counts']['high'], 1)
        self.assertEqual(result['engine_files']['api_security'], -1)

        finding = Finding.objects.get(run=run)
        self.assertEqual(finding.engine, 'api_security')
        self.assertEqual(finding.severity, 'high')
        self.assertEqual(finding.cwe, 'CWE-89')
        self.assertIn('params.q', finding.location)
        self.assertEqual(finding.status, Finding.STATUS_OPEN)
        self.assertEqual(finding.raw['injection']['payload'], "' OR '1'='1")
        self.assertIn('You have an error', finding.raw['response']['body'])
        # 命中后再跑一次不得重复落库（fingerprint 去重）
        self.assertEqual(Finding.objects.filter(run=run).count(), 1)

    def test_base_url_is_joined_for_relative_paths(self):
        """M3 回归：相对路径接口必须拼上 ProjectEnvironment.base_url。"""
        run = self._make_run(rule_ids=[self._sqli_rule().id])
        _result, sender = self._run(run)
        self.assertTrue(sender.calls)
        for call in sender.calls:
            self.assertTrue(
                call['url'].startswith('http://127.0.0.1:8000/api/search'),
                f'base_url 未拼接：{call["url"]}',
            )

    def test_baseline_identical_response_suppresses_false_positive(self):
        """接口本身返回 SQL 报错文案时，注入未改变响应 → 不判为漏洞。"""
        run = self._make_run(rule_ids=[self._sqli_rule().id])
        result, _ = self._run(run, lambda kwargs: _FakeResponse(500, 'You have an error in your SQL syntax'))
        self.assertEqual(result['counts']['high'], 0)
        self.assertEqual(Finding.objects.filter(run=run).count(), 0)
        self.assertEqual(result['status'], 'success')

    def test_baseline_can_be_disabled(self):
        run = self._make_run(rule_ids=[self._sqli_rule().id], compare_baseline=False)
        result, _ = self._run(run, lambda kwargs: _FakeResponse(500, 'You have an error in your SQL syntax'))
        # 关掉基线比对 → 命中（这正说明基线比对是真实生效的开关）
        self.assertEqual(result['counts']['high'], 1)

    def test_unauth_hit_strips_credentials(self):
        self.api_request.headers = {'Authorization': 'Bearer token'}
        self.api_request.save(update_fields=['headers'])
        rule = ApiSecurityRule.objects.get(category='unauth')

        def handler(kwargs):
            if 'Authorization' in (kwargs.get('headers') or {}):
                return _FakeResponse(401, 'unauthorized')
            return _FakeResponse(200, '{"data": [1, 2, 3]}')

        run = self._make_run(rule_ids=[rule.id])
        result, sender = self._run(run, handler)
        self.assertEqual(result['counts']['high'], 1)
        finding = Finding.objects.get(run=run)
        self.assertEqual(finding.cwe, 'CWE-306')
        # 基线 + 剥离 Authorization 的变体（全剥离变体在只有 1 个头时不生成）
        self.assertEqual(len(sender.calls), 2)

    def test_unauth_without_credentials_reuses_baseline_response(self):
        """请求本就没带凭证 → "无凭证"变体与基线同请求，必须复用而不是重发。"""
        rule = ApiSecurityRule.objects.get(category='unauth')
        run = self._make_run(rule_ids=[rule.id])
        result, sender = self._run(run, lambda kwargs: _FakeResponse(200, '{"data": 1}'))
        self.assertEqual(result['counts']['high'], 1)
        self.assertEqual(len(sender.calls), 1, '基线响应未被复用，发了重复请求')

        # 复用基线的变体**不算**发过请求，否则摘要里的"实际请求数"会虚报成 2 倍
        import json
        from pathlib import Path

        summary = json.loads(Path(result['artifacts']['summary']).read_text(encoding='utf-8'))
        self.assertEqual(summary['requests_ok'], 1)
        self.assertEqual(summary['variants_run'], 1)

    def test_all_sends_failed_reports_failed(self):
        """⚠️ 09-11 教训：打不出去绝不能报"成功且无漏洞"。"""
        import requests

        run = self._make_run(rule_ids=[self._sqli_rule().id])
        result, _ = self._run(run, lambda kwargs: requests.ConnectionError('connection refused'))
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(result['engine_status']['api_security'].startswith('failed'))
        self.assertIn('所有请求均失败', result['error'])
        self.assertEqual(Finding.objects.filter(run=run).count(), 0)

    def test_variant_cap_is_reported(self):
        self.api_request.params = {f'p{i}': 'v' for i in range(20)}
        self.api_request.save(update_fields=['params'])
        run = self._make_run(rule_ids=[self._sqli_rule().id], max_variants=3)
        result, sender = self._run(run)
        self.assertTrue(result['engine_status']['api_security'].startswith('warn'))
        self.assertIn('上限', result['error'])
        self.assertIn('上限', result['engine_status']['api_security'])

    def test_cancel_requested_short_circuits(self):
        from apps.core import long_task as lt
        from .services import MODULE

        run = self._make_run(rule_ids=[self._sqli_rule().id])
        lt.request_cancel(MODULE, run.id)
        try:
            result, sender = self._run(run)
        finally:
            lt.clear_cancel_flag(lt.get_run_dir(MODULE, run.id))
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['engine_status']['api_security'], 'cancelled')
        self.assertEqual(sender.calls, [])

    def test_summary_artifact_is_written(self):
        run = self._make_run(rule_ids=[self._sqli_rule().id])
        result, _ = self._run(run)
        self.assertIn('summary', result['artifacts'])
        import json
        from pathlib import Path

        summary = json.loads(Path(result['artifacts']['summary']).read_text(encoding='utf-8'))
        self.assertEqual(summary['engine'], 'api_security')
        self.assertEqual(summary['environment']['base_url'], 'http://127.0.0.1:8000')

    def test_unknown_request_ids_are_reported_not_fatal(self):
        run = self._make_run(
            rule_ids=[self._sqli_rule().id],
            api_request_ids=[self.api_request.id, 999999],
        )
        result, _ = self._run(run)
        self.assertEqual(result['status'], 'success')
        self.assertIn('999999', result['error'])

    def test_no_executable_request_reports_failed(self):
        run = self._make_run(api_request_ids=[999999])
        result, sender = self._run(run)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(sender.calls, [])

    # --- 硬拦截 ---

    def test_production_environment_is_blocked(self):
        self.env.is_production = True
        self.env.save(update_fields=['is_production'])
        run = self._make_run(rule_ids=[self._sqli_rule().id])
        result, sender = self._run(run)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('生产环境禁止执行接口安全测试', result['error'])
        self.assertEqual(sender.calls, [], '生产环境拦截后仍发出了请求')

    def test_production_environment_allowed_when_explicitly_flagged(self):
        self.env.is_production = True
        self.env.save(update_fields=['is_production'])
        run = self._make_run(rule_ids=[self._sqli_rule().id], allow_production=True)
        result, sender = self._run(run)
        self.assertEqual(result['status'], 'success')
        self.assertTrue(sender.calls)

    def test_missing_environment_is_rejected(self):
        run = self._make_run(environment_id=None)
        run.task.environment = None
        run.task.save(update_fields=['environment'])
        result, sender = self._run(run)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('未指定目标环境', result['error'])
        self.assertEqual(sender.calls, [])

    def test_environment_of_another_project_is_rejected(self):
        other = Project.objects.create(name='s4-other', owner=self.owner)
        other_env = ProjectEnvironment.objects.create(
            project=other, name='别的环境', base_url='http://127.0.0.1:9001',
        )
        run = self._make_run(environment_id=other_env.id)
        result, _ = self._run(run)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('未指定目标环境', result['error'])

    def test_dangerous_rule_requires_explicit_allow(self):
        rule = ApiSecurityRule.objects.get(category='cmdi')
        run = self._make_run(rule_ids=[rule.id])
        result, sender = self._run(run)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('允许危险规则', result['error'])
        self.assertEqual(sender.calls, [])

    def test_findings_are_marked_ignored_when_whitelisted(self):
        from .models import FindingIgnore

        rule = self._sqli_rule()
        run = self._make_run(rule_ids=[rule.id])
        target = f'{self.api_request.method} {self.api_request.url}'
        fp = Finding.make_fingerprint('api_security', str(rule.id), target, 'params.q')
        FindingIgnore.objects.create(project=self.project, fingerprint=fp, reason='false_positive')

        def handler(kwargs):
            injected = (kwargs.get('params') or {}).get('q') != '1'
            return _FakeResponse(500, 'You have an error in your SQL syntax') if injected \
                else _FakeResponse(200, 'ok')

        result, _ = self._run(run, handler)
        finding = Finding.objects.get(run=run)
        self.assertEqual(finding.status, Finding.STATUS_IGNORED)
        # 白名单命中也计入 counts（与 SAST 分支语义一致：漏洞存在，只是被压住）
        self.assertEqual(result['counts']['high'], 1)


# --------------------------------------------------------------------------- #
# execute 接口
# --------------------------------------------------------------------------- #

class ExecuteApiTargetTests(APITestCase):
    """``ScanTaskViewSet.execute`` 对 api 目标的放行与前置校验。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='s4_exec_owner', password='x')
        self.project = Project.objects.create(name='s4-exec', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://127.0.0.1:8000',
        )
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.api_request = ApiRequest.objects.create(
            collection=self.collection, name='接口', method='GET',
            url='/api/x', params={}, headers={}, created_by=self.owner,
        )
        self.task = ScanTask.objects.create(
            project=self.project, name='api任务', target_type=ScanTask.TARGET_API,
        )
        self.client.force_authenticate(user=self.owner)

    def _url(self):
        return f'/api/security-testing/scan-tasks/{self.task.id}/execute/'

    def test_api_target_does_not_require_engines(self):
        with mock.patch('apps.security_testing.views.run_security_scan_task.apply_async') as dispatch:
            resp = self.client.post(self._url(), {
                'api_request_ids': [self.api_request.id],
                'environment_id': self.env.id,
            }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(dispatch.called)
        snapshot = resp.data['config_snapshot']
        self.assertEqual(snapshot['engines'], ['api_security'])
        self.assertEqual(snapshot['api_request_ids'], [self.api_request.id])
        self.assertEqual(snapshot['environment_id'], self.env.id)
        self.assertFalse(snapshot['allow_dangerous'])
        self.assertTrue(snapshot['compare_baseline'])

    def test_non_api_target_still_requires_engines(self):
        code_task = ScanTask.objects.create(
            project=self.project, name='code任务', target_type=ScanTask.TARGET_CODE, engines=[],
        )
        resp = self.client.post(
            f'/api/security-testing/scan-tasks/{code_task.id}/execute/', {}, format='json',
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('未指定扫描引擎', resp.data['detail'])

    def test_missing_api_request_ids_is_rejected(self):
        resp = self.client.post(self._url(), {'environment_id': self.env.id}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('待测接口', resp.data['detail'])

    def test_missing_environment_is_rejected(self):
        resp = self.client.post(self._url(), {'api_request_ids': [self.api_request.id]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('目标环境', resp.data['detail'])

    def test_production_environment_is_rejected_fast(self):
        self.env.is_production = True
        self.env.save(update_fields=['is_production'])
        resp = self.client.post(self._url(), {
            'api_request_ids': [self.api_request.id], 'environment_id': self.env.id,
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('生产环境', resp.data['detail'])

    def test_bad_request_id_is_rejected(self):
        resp = self.client.post(self._url(), {
            'api_request_ids': ['abc'], 'environment_id': self.env.id,
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('非法的接口 ID', resp.data['detail'])

    # --- 引擎与目标类型的自洽性（防止"配错引擎被静默跳过"）---

    def _create_task(self, target_type, engines):
        return self.client.post('/api/security-testing/scan-tasks/', {
            'project': self.project.id, 'name': f'task-{target_type}',
            'target_type': target_type, 'engines': engines,
        }, format='json')

    def test_api_task_accepts_api_security_engine(self):
        resp = self._create_task('api', ['api_security'])
        self.assertEqual(resp.status_code, 201, resp.data)

    def test_api_task_rejects_subprocess_engines(self):
        resp = self._create_task('api', ['semgrep'])
        self.assertEqual(resp.status_code, 400)
        self.assertIn('仅支持', str(resp.data['engines']))

    def test_code_task_rejects_api_security_engine(self):
        resp = self._create_task('code', ['api_security'])
        self.assertEqual(resp.status_code, 400)
        self.assertIn('仅用于接口目标', str(resp.data['engines']))

    def test_code_task_still_accepts_subprocess_engines(self):
        resp = self._create_task('code', ['semgrep', 'bandit'])
        self.assertEqual(resp.status_code, 201, resp.data)

    def test_unknown_engine_is_still_rejected(self):
        resp = self._create_task('code', ['nope'])
        self.assertEqual(resp.status_code, 400)
        self.assertIn('未知引擎', str(resp.data['engines']))


class ApiSecurityRuleApiTests(APITestCase):
    """规则库接口：severity 字段与内置规则只读约束。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='s4_rule_api', password='x')
        self.project = Project.objects.create(name='s4-rule-api', owner=self.owner)
        self.client.force_authenticate(user=self.owner)

    def test_builtin_rules_are_listed_with_severity(self):
        resp = self.client.get('/api/security-testing/api-security-rules/?page_size=100')
        self.assertEqual(resp.status_code, 200)
        results = resp.data['results']
        self.assertGreaterEqual(len(results), 10)
        severities = {r['severity'] for r in results}
        self.assertTrue(severities <= {c[0] for c in SEVERITY_CHOICES})
        self.assertTrue(all('severity_display' in r for r in results))

    def test_custom_rule_can_set_severity(self):
        resp = self.client.post('/api/security-testing/api-security-rules/', {
            'category': 'xss', 'name': '自定义规则', 'payload_template': '<x>',
            'matcher': {'type': 'regex', 'expr': 'x', 'expect': True},
            'risk_level': 'safe', 'severity': 'critical', 'project': self.project.id,
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['severity'], 'critical')

    def test_builtin_rule_is_read_only_but_can_toggle_active(self):
        rule = ApiSecurityRule.objects.filter(is_builtin=True).first()
        url = f'/api/security-testing/api-security-rules/{rule.id}/'
        resp = self.client.patch(url, {'name': '改名'}, format='json')
        self.assertEqual(resp.status_code, 403)
        resp = self.client.patch(url, {'is_active': False}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)

    def test_invalid_matcher_is_rejected(self):
        resp = self.client.post('/api/security-testing/api-security-rules/', {
            'category': 'xss', 'name': '坏规则', 'payload_template': '<x>',
            'matcher': {'expr': 'no-type'},
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('matcher', resp.data)

    def test_missing_cross_module_symbols(self):
        """守住"删掉/改名了被引用的常量"这类静默断裂。"""
        self.assertTrue(callable(judge_response))
        self.assertTrue(callable(generate_variants))
