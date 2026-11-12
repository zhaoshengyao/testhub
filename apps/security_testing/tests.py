# -*- coding: utf-8 -*-
"""安全扫描模块单元测试。

约束（对齐 apps/perf_testing/tests.py 的哲学）：**不联网、不真跑引擎**。
- 引擎输出解析：喂**内置 JSON 字符串**，只断言归一化结果；
- 命令构造：monkeypatch ``tool_registry.build_command``，只断言参数里有没有关键 flag
  （避免测试依赖本机是否装了 semgrep/npm）；
- API：用 APITestCase + force_authenticate，自建带唯一后缀的临时项目/数据。

⚠️ 本文件的首要目的是**守住 2026-09-10 的 P0**：
``adapters.py`` 曾引用未导入的 ``Finding.SEVERITY_*``（类上也不存在这些属性），
导致 5 个引擎在输出解析阶段全部 ``NameError`` → 漏洞永不落库。
``AdapterSeverityTests`` 与 ``AdapterParseTests`` 即是该缺陷的回归护栏。
"""
import json
import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from rest_framework.test import APITestCase

from apps.core import tool_registry
from apps.projects.models import Project

from .adapters import (
    ADAPTERS,
    BanditAdapter,
    DetectSecretsAdapter,
    NpmAuditAdapter,
    PipAuditAdapter,
    SemgrepAdapter,
    _is_git_repo,
    _json_loads_loose,
    resolve_scan_dir,
)
from .models import (
    SEVERITY_CHOICES,
    SEVERITY_HIGH,
    SEVERITY_INFO,
    SEVERITY_MEDIUM,
    Finding,
    FindingIgnore,
    ScanRun,
)

User = get_user_model()

SEVERITY_VALUES = {c[0] for c in SEVERITY_CHOICES}


def _patch_build_command():
    """把 ``tool_registry.build_command`` 换成透传（返回 [name, *args]），使命令断言与工具是否安装解耦。"""
    return mock.patch.object(
        tool_registry, 'build_command',
        side_effect=lambda name, args=None: [name, *list(args or [])],
    )


# --------------------------------------------------------------------------- #
# 严重度归一化（P0 回归护栏）
# --------------------------------------------------------------------------- #

class AdapterSeverityTests(SimpleTestCase):
    """5 个引擎的 normalize_severity 都不得抛异常，且返回合法五档值。"""

    def test_all_adapters_normalize_without_crash(self):
        for engine, adapter in ADAPTERS.items():
            for raw in ('ERROR', 'HIGH', 'MEDIUM', 'MODERATE', 'LOW', 'WARNING', 'INFO', '', None, 'whatever'):
                with self.subTest(engine=engine, raw=raw):
                    result = adapter.normalize_severity(raw)
                    self.assertIn(result, SEVERITY_VALUES)

    def test_semgrep_mapping(self):
        a = SemgrepAdapter()
        self.assertEqual(a.normalize_severity('ERROR'), SEVERITY_HIGH)
        self.assertEqual(a.normalize_severity('WARNING'), SEVERITY_MEDIUM)
        self.assertEqual(a.normalize_severity('INFO'), SEVERITY_INFO)
        # 未命中一律降级为 info，而不是丢弃 / 崩溃
        self.assertEqual(a.normalize_severity('nonsense'), SEVERITY_INFO)

    def test_npm_moderate_maps_to_medium(self):
        # npm 用 'moderate' 而非 'medium'，是历史坑点
        self.assertEqual(NpmAuditAdapter().normalize_severity('MODERATE'), SEVERITY_MEDIUM)

    def test_secret_and_pip_always_high(self):
        self.assertEqual(DetectSecretsAdapter().normalize_severity(''), SEVERITY_HIGH)
        self.assertEqual(PipAuditAdapter().normalize_severity(''), SEVERITY_HIGH)


# --------------------------------------------------------------------------- #
# 输出解析
# --------------------------------------------------------------------------- #

class AdapterParseTests(SimpleTestCase):
    """各引擎 parse_output 能把内置样例 JSON 解析成归一化 Finding dict。"""

    def _one(self, adapter, stdout):
        items = list(adapter.parse_output(stdout))
        self.assertTrue(items, f'{adapter.engine} 未解析出任何结果')
        return items[0]

    def test_semgrep_parse(self):
        stdout = (
            'some progress noise\n'
            + json.dumps({
                'results': [{
                    'check_id': 'python.lang.security.exec',
                    'path': 'app/views.py',
                    'start': {'line': 42},
                    'extra': {'severity': 'ERROR', 'message': 'Use of exec',
                              'metadata': {'cwe': ['CWE-78']}},
                }],
                'paths': {'scanned': ['app/views.py', 'app/models.py']},
            })
        )
        item = self._one(SemgrepAdapter(), stdout)
        self.assertEqual(item['engine'], 'semgrep')
        self.assertEqual(item['rule_id'], 'python.lang.security.exec')
        self.assertEqual(item['severity'], SEVERITY_HIGH)
        self.assertEqual(item['location'], 'app/views.py:42')
        self.assertEqual(item['cwe'], 'CWE-78')

    def test_bandit_parse(self):
        stdout = json.dumps({
            'results': [{
                'filename': 'svc.py', 'line_number': 5, 'test_id': 'B301',
                'test_name': 'blacklist', 'issue_severity': 'HIGH',
                'issue_text': 'Pickle deserialization', 'issue_cwe': {'id': 'CWE-502'},
            }],
            'metrics': {'svc.py': {}, 'other.py': {}, '_totals': {}},
        })
        item = self._one(BanditAdapter(), stdout)
        self.assertEqual(item['severity'], SEVERITY_HIGH)
        self.assertEqual(item['location'], 'svc.py:5')
        self.assertEqual(item['cwe'], 'CWE-502')

    def test_detect_secrets_parse(self):
        stdout = json.dumps({
            'results': {'conf.py': [{'filename': 'conf.py', 'line_number': 3,
                                     'type': 'AWS Access Key'}]},
            'version': '1.5.0',
        })
        item = self._one(DetectSecretsAdapter(), stdout)
        self.assertEqual(item['severity'], SEVERITY_HIGH)
        self.assertEqual(item['cwe'], 'CWE-798')
        self.assertEqual(item['rule_id'], 'AWS Access Key')
        self.assertEqual(item['location'], 'conf.py:3')

    def test_pip_audit_parse(self):
        stdout = json.dumps({
            'dependencies': [{
                'name': 'requests', 'version': '2.19.0',
                'vulns': [{'id': 'GHSA-xxxx', 'aliases': ['CVE-2018-18074'],
                           'fix_versions': ['2.31.0'], 'description': 'CVE desc'}],
            }],
        })
        item = self._one(PipAuditAdapter(), stdout)
        self.assertEqual(item['severity'], SEVERITY_HIGH)
        self.assertEqual(item['cve'], 'CVE-2018-18074')  # 别名里的 CVE 优先
        self.assertEqual(item['target'], 'requests==2.19.0')

    def test_npm_audit_parse(self):
        stdout = json.dumps({
            'vulnerabilities': {
                'lodash': {
                    'severity': 'high', 'range': '<4.17.21',
                    'via': [{'title': 'Prototype Pollution', 'cve': 'CVE-2020-8203'}],
                },
            },
        })
        item = self._one(NpmAuditAdapter(), stdout)
        self.assertEqual(item['severity'], SEVERITY_HIGH)
        self.assertEqual(item['cve'], 'CVE-2020-8203')
        self.assertEqual(item['rule_id'], 'npm:lodash')

    def test_parse_empty_output_is_safe(self):
        for engine, adapter in ADAPTERS.items():
            with self.subTest(engine=engine):
                self.assertEqual(list(adapter.parse_output('')), [])
                self.assertEqual(list(adapter.parse_output('no json here')), [])


class AdapterScannedFilesTests(SimpleTestCase):
    """scanned_files 语义：0 = 扫了 0 个文件（异常）；-1 = 引擎不告知。"""

    def test_semgrep_counts_scanned_paths(self):
        stdout = json.dumps({'results': [], 'paths': {'scanned': ['a.py', 'b.py', 'c.py']}})
        self.assertEqual(SemgrepAdapter().scanned_files(stdout), 3)

    def test_bandit_counts_metric_keys(self):
        stdout = json.dumps({'metrics': {'a.py': {}, 'b.py': {}, '_totals': {}}})
        self.assertEqual(BanditAdapter().scanned_files(stdout), 2)

    def test_detect_secrets_returns_minus_one(self):
        # 空结果只说明"没发现密钥"，不能说明"没扫到文件"
        self.assertEqual(DetectSecretsAdapter().scanned_files(json.dumps({'results': {}})), -1)
        self.assertEqual(DetectSecretsAdapter().scanned_files(''), -1)

    def test_pip_audit_and_npm_counts(self):
        self.assertEqual(
            PipAuditAdapter().scanned_files(json.dumps({'dependencies': [{'name': 'x'}]})), 1)
        self.assertEqual(
            NpmAuditAdapter().scanned_files(json.dumps({'vulnerabilities': {'a': {}, 'b': {}}})), 2)


class AdapterParseErrorTests(SimpleTestCase):
    """``output_parse_error``：把「输出不可解析」与「引擎没扫到文件」分开。

    历史缺陷：stdout 被管道截断 → JSON 解析失败 → 结果为空 → 却报成
    "未扫描到任何文件（检查路径/是否被 gitignore 排除）"，把用户引向错误方向
    （P0 修复的配套判据）。
    """

    ALL_ADAPTERS = (SemgrepAdapter, BanditAdapter, DetectSecretsAdapter,
                    PipAuditAdapter, NpmAuditAdapter)

    def test_valid_json_is_not_an_error(self):
        for cls in self.ALL_ADAPTERS:
            with self.subTest(adapter=cls.__name__):
                self.assertEqual(cls().output_parse_error('{"results": []}'), '')

    def test_empty_json_object_is_not_an_error(self):
        # `{}` 是 falsy —— 判据若写成 `if _json_loads_loose(text):` 就会误报
        self.assertEqual(SemgrepAdapter().output_parse_error('{}'), '')

    def test_json_with_text_prefix_is_ok(self):
        # 多个工具会在 JSON 前打进度/告警，`_json_loads_loose` 应能抠出来
        self.assertEqual(
            SemgrepAdapter().output_parse_error('scanning 12 files...\n{"results": []}'), '')

    def test_truncated_json_reports_error(self):
        # 管道被截断的典型形态：括号没闭合
        truncated = '{"results": [{"check_id": "x", "path": "a.py"'
        err = SemgrepAdapter().output_parse_error(truncated)
        self.assertTrue(err, '截断的输出必须被判为不可解析')
        self.assertIn('无法解析', err)

    def test_truncated_output_not_reported_as_zero_files(self):
        """关键区分：截断的 stdout 绝不能落进"未扫描到任何文件"这条误导性结论。"""
        adapter = BanditAdapter()
        truncated = '{"results": [{"issue_severity": "HIGH"'
        # 文件数判据会得出 0（异常），若只看它就会报"没扫到文件"
        self.assertEqual(adapter.scanned_files(truncated), 0)
        # 解析判据必须先命中，把结论纠正为"输出不可解析"
        self.assertNotEqual(adapter.output_parse_error(truncated), '')

    def test_empty_output_reports_error(self):
        err = BanditAdapter().output_parse_error('')
        self.assertTrue(err)
        self.assertIn('没有任何输出', err)

    def test_whitespace_output_reports_error(self):
        self.assertNotEqual(DetectSecretsAdapter().output_parse_error('  \n \t '), '')


# --------------------------------------------------------------------------- #
# 命令构造（monkeypatch，不依赖本机工具）
# --------------------------------------------------------------------------- #

class BuildCommandTests(SimpleTestCase):
    def test_semgrep_flags(self):
        with _patch_build_command(), tempfile.TemporaryDirectory() as d:
            # 造一个 .git 目录 → 视为 git 仓库 → 不应加 --no-git-ignore
            os.mkdir(os.path.join(d, '.git'))
            args = SemgrepAdapter().build_command(d)
            self.assertIn('--config', args)
            self.assertIn('p/python', args)          # 绝不用 --config auto
            self.assertIn('--metrics=off', args)
            self.assertNotIn('--no-git-ignore', args)
            # 实测：--severity 与自定义 --config 组合会静默扫 0 个文件 → 绝不能带
            self.assertNotIn('--severity', args)

    def test_semgrep_non_git_adds_no_git_ignore(self):
        with _patch_build_command(), tempfile.TemporaryDirectory() as d:
            self.assertFalse(_is_git_repo(d))
            args = SemgrepAdapter().build_command(d)
            self.assertIn('--no-git-ignore', args)

    def test_detect_secrets_no_json_flag(self):
        with _patch_build_command():
            args = DetectSecretsAdapter().build_command('.')
            self.assertIn('scan', args)
            self.assertIn('--all-files', args)
            self.assertNotIn('--json', args)  # 加了会 unrecognized arguments

    def test_pip_audit_requirements(self):
        with _patch_build_command():
            args = PipAuditAdapter().build_command('.', {'requirements_file': 'req-dev.txt'})
            self.assertIn('-r', args)
            self.assertIn('req-dev.txt', args)

    def test_npm_audit_json(self):
        with _patch_build_command():
            args = NpmAuditAdapter().build_command('.')
            self.assertIn('audit', args)
            self.assertIn('--json', args)

    def test_build_command_raises_when_tool_missing(self):
        # 不 patch → 未安装的工具应抛 RuntimeError（调用方据此降级）
        with mock.patch.object(tool_registry, 'resolve') as m:
            m.return_value = mock.Mock(available=False, error='nope')
            with self.assertRaises(RuntimeError):
                SemgrepAdapter().build_command('.')


# --------------------------------------------------------------------------- #
# 路径安全 / JSON 抠取
# --------------------------------------------------------------------------- #

class ResolveScanDirTests(SimpleTestCase):
    def test_dot_resolves_to_base_dir(self):
        from django.conf import settings
        self.assertEqual(resolve_scan_dir('.'), str(settings.BASE_DIR))
        self.assertEqual(resolve_scan_dir(''), str(settings.BASE_DIR))

    def test_subdir_allowed(self):
        from django.conf import settings
        self.assertEqual(
            resolve_scan_dir('frontend'), os.path.join(str(settings.BASE_DIR), 'frontend'))

    def test_traversal_rejected(self):
        for bad in ('../..', '..', 'a/../../../..'):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    resolve_scan_dir(bad)

    def test_absolute_outside_rejected(self):
        with self.assertRaises(ValueError):
            resolve_scan_dir(os.path.abspath(os.sep))  # C:\ 或 /


class JsonLooseTests(SimpleTestCase):
    def test_extracts_json_after_prefix(self):
        self.assertEqual(_json_loads_loose('warning: blah\n{"a": 1}'), {'a': 1})

    def test_none_on_empty_or_no_brace(self):
        self.assertIsNone(_json_loads_loose(''))
        self.assertIsNone(_json_loads_loose('no braces'))
        self.assertIsNone(_json_loads_loose('{broken'))


# --------------------------------------------------------------------------- #
# 指纹去重
# --------------------------------------------------------------------------- #

class FingerprintTests(SimpleTestCase):
    def test_stable_and_unique(self):
        a = Finding.make_fingerprint('semgrep', 'rule', 'f.py', 'f.py:10')
        b = Finding.make_fingerprint('semgrep', 'rule', 'f.py', 'f.py:10')
        c = Finding.make_fingerprint('semgrep', 'rule', 'f.py', 'f.py:11')
        d = Finding.make_fingerprint('bandit', 'rule', 'f.py', 'f.py:10')
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)  # 不同行 → 不同漏洞
        self.assertNotEqual(a, d)  # 不同引擎 → 不同漏洞
        self.assertEqual(len(a), 64)


# --------------------------------------------------------------------------- #
# API：权限隔离 / raw 字段 / 加白
# --------------------------------------------------------------------------- #

class SecurityApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user('sec_owner', password='x')
        self.other = User.objects.create_user('sec_other', password='x')
        self.member = User.objects.create_user('sec_member', password='x')

        self.p1 = Project.objects.create(name='p1-sec', owner=self.owner)
        self.p2 = Project.objects.create(name='p2-other', owner=self.other)

        self.run1 = ScanRun.objects.create(task=None, project=self.p1, status=ScanRun.STATUS_SUCCESS)
        self.run2 = ScanRun.objects.create(task=None, project=self.p2, status=ScanRun.STATUS_SUCCESS)

        self.f1 = Finding.objects.create(
            run=self.run1, project=self.p1, engine='semgrep', rule_id='r1',
            severity=SEVERITY_HIGH, title='own finding', target='a.py', location='a.py:1',
            fingerprint=Finding.make_fingerprint('semgrep', 'r1', 'a.py', 'a.py:1'),
            raw={'secret': 'code snippet'},
        )
        self.f2 = Finding.objects.create(
            run=self.run2, project=self.p2, engine='bandit', rule_id='r2',
            severity=SEVERITY_HIGH, title='other finding', target='b.py', location='b.py:2',
            fingerprint=Finding.make_fingerprint('bandit', 'r2', 'b.py', 'b.py:2'),
        )

    def test_list_only_own_project_findings(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get('/api/security-testing/findings/')
        self.assertEqual(resp.status_code, 200)
        ids = {r['id'] for r in resp.data['results']}
        self.assertIn(self.f1.id, ids)
        self.assertNotIn(self.f2.id, ids)

    def test_member_can_see_project(self):
        self.p1.members.add(self.member)
        self.client.force_authenticate(self.member)
        resp = self.client.get('/api/security-testing/findings/')
        ids = {r['id'] for r in resp.data['results']}
        self.assertIn(self.f1.id, ids)

    def test_list_excludes_raw_detail_includes_raw(self):
        self.client.force_authenticate(self.owner)
        lst = self.client.get('/api/security-testing/findings/')
        self.assertNotIn('raw', lst.data['results'][0])

        detail = self.client.get(f'/api/security-testing/findings/{self.f1.id}/')
        self.assertEqual(detail.status_code, 200)
        self.assertIn('raw', detail.data)
        self.assertEqual(detail.data['raw'], {'secret': 'code snippet'})

    def test_cannot_read_other_project_finding_detail(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get(f'/api/security-testing/findings/{self.f2.id}/')
        self.assertEqual(resp.status_code, 404)

    def test_ignore_creates_whitelist_and_marks_findings(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.post(
            f'/api/security-testing/findings/{self.f1.id}/ignore/',
            {'reason': 'false_positive'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.f1.refresh_from_db()
        self.assertEqual(self.f1.status, Finding.STATUS_IGNORED)
        self.assertTrue(FindingIgnore.objects.filter(
            project=self.p1, fingerprint=self.f1.fingerprint).exists())

    def test_ignore_is_idempotent(self):
        self.client.force_authenticate(self.owner)
        url = f'/api/security-testing/findings/{self.f1.id}/ignore/'
        first = self.client.post(url, {'reason': 'false_positive'}, format='json')
        second = self.client.post(url, {'reason': 'accepted', 'note': 'second'}, format='json')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(first.data['created'])
        self.assertFalse(second.data['created'])
        self.assertEqual(FindingIgnore.objects.filter(project=self.p1).count(), 1)
        self.assertEqual(
            FindingIgnore.objects.get(project=self.p1).reason, FindingIgnore.REASON_ACCEPTED)

    def test_delete_ignore_restores_open(self):
        FindingIgnore.objects.create(project=self.p1, fingerprint=self.f1.fingerprint,
                                     reason='false_positive')
        self.f1.status = Finding.STATUS_IGNORED
        self.f1.save(update_fields=['status'])
        ignore = FindingIgnore.objects.get(project=self.p1, fingerprint=self.f1.fingerprint)

        self.client.force_authenticate(self.owner)
        resp = self.client.delete(f'/api/security-testing/finding-ignores/{ignore.id}/')
        self.assertEqual(resp.status_code, 204)
        self.f1.refresh_from_db()
        self.assertEqual(self.f1.status, Finding.STATUS_OPEN)

    def test_tool_health_endpoint(self):
        self.client.force_authenticate(self.owner)
        resp = self.client.get('/api/security-testing/tools/?probe=false')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['tools']), len(ADAPTERS))
        self.assertTrue(resp.data['notices'])  # 能力边界必须显式标注


class SecurityWriteGuardTests(APITestCase):
    """P3：只读资源不得被随意 POST/PATCH 改写。"""

    def setUp(self):
        self.owner = User.objects.create_user('wg_owner', password='x')
        self.project = Project.objects.create(name='wg-sec', owner=self.owner)
        self.run = ScanRun.objects.create(task=None, project=self.project)
        self.finding = Finding.objects.create(
            run=self.run, project=self.project, engine='semgrep', rule_id='r',
            severity=SEVERITY_HIGH, title='t', target='a.py', location='a.py:1',
            fingerprint=Finding.make_fingerprint('semgrep', 'r', 'a.py', 'a.py:1'),
        )
        self.client.force_authenticate(self.owner)

    def test_cannot_create_scan_run_directly(self):
        resp = self.client.post('/api/security-testing/scan-runs/', {
            'project': self.project.id, 'status': 'running',
        }, format='json')
        self.assertEqual(resp.status_code, 405)

    def test_cannot_create_finding_directly(self):
        resp = self.client.post('/api/security-testing/findings/', {
            'run': self.run.id, 'project': self.project.id, 'engine': 'semgrep',
            'title': 'x', 'fingerprint': 'f' * 64,
        }, format='json')
        self.assertEqual(resp.status_code, 405)

    def test_patch_finding_only_allows_status(self):
        resp = self.client.patch(
            f'/api/security-testing/findings/{self.finding.id}/',
            {'status': 'fixed', 'title': 'hacked'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.finding.refresh_from_db()
        self.assertEqual(self.finding.status, Finding.STATUS_FIXED)
        self.assertEqual(self.finding.title, 't')  # 只读字段未被改写
