# -*- coding: utf-8 -*-
"""C 方案（Finding 跨次去重双视图 + 白名单过期）单元测试。

方案依据：``docs/Finding跨次去重语义调研_2026-09-15.md``。
落库语义**不变**（每次扫描一份观测快照，唯一键 ``(run, fingerprint)``），
跨次去重只在查询层做 —— 本文件守住的都是"静默失效"类问题：

1. 概览「总漏洞」按行计数 → 同一问题扫 N 次显示 N 条（C3）；
2. 列表按行返回 → 翻页被同一问题的重复项占满（C4）；
3. ``FindingIgnore.expires_at`` 写进库但没有任何查询用它 → "临时加白 7 天"形同虚设（C2）；
4. ``PATCH status`` 只改一行 → 聚合视图里代表行是**另一行**，用户改了却看不到变化（C5）。

⚠️ 若有人把去重挪回 ``get_queryset``，``test_severity_filter_applies_before_dedup`` 会失败 ——
那条用例存在的唯一目的就是钉住"先筛行、再聚合"的顺序。
"""
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APITestCase

from apps.core import long_task as lt
from apps.projects.models import Project

from .models import (
    SEVERITY_HIGH,
    SEVERITY_LOW,
    Finding,
    FindingIgnore,
    ScanRun,
)

User = get_user_model()

LIST_URL = '/api/security-testing/findings/'
STATS_URL = '/api/security-testing/findings/statistics/'


def mk_finding(run, project, *, rule_id='r1', target='a.py', location='a.py:1',
               severity=SEVERITY_HIGH, title='t', status=Finding.STATUS_OPEN):
    """造一条观测行；指纹由四要素决定，故同 rule/target/location 即"同一问题"。"""
    return Finding.objects.create(
        run=run, project=project, engine='semgrep', rule_id=rule_id,
        severity=severity, title=title, target=target, location=location,
        fingerprint=Finding.make_fingerprint('semgrep', rule_id, target, location),
        status=status,
    )


@override_settings(TASK_RUNS_ROOT=tempfile.mkdtemp(prefix='testhub_dedup_'))
class FindingDedupTests(APITestCase):
    """列表 / 详情 / 统计 / PATCH 的两种口径。"""

    def setUp(self):
        self.user = User.objects.create_user('dedup_u', password='x')
        self.project = Project.objects.create(name='dedup-p', owner=self.user)
        self.runs = [
            ScanRun.objects.create(task=None, project=self.project, status=ScanRun.STATUS_SUCCESS)
            for _ in range(3)
        ]
        # 同一个问题被扫出 3 次：前两次 high，最近一次被引擎降级为 low
        self.f1 = mk_finding(self.runs[0], self.project, severity=SEVERITY_HIGH)
        self.f2 = mk_finding(self.runs[1], self.project, severity=SEVERITY_HIGH)
        self.f3 = mk_finding(self.runs[2], self.project, severity=SEVERITY_LOW)
        # 另一个问题，只在最近一次扫描里出现
        self.other = mk_finding(
            self.runs[2], self.project, rule_id='r2', target='b.py', location='b.py:9')

        # first_seen_at 是 auto_now_add，测试里要人为拉开时间差（否则 3 行同秒）
        self.oldest = timezone.now() - timedelta(days=10)
        Finding.objects.filter(id=self.f1.id).update(first_seen_at=self.oldest)

        self.client.force_authenticate(self.user)

    # --- C4：问题清单视图（默认）---

    def test_default_list_keeps_one_row_per_problem(self):
        resp = self.client.get(LIST_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 2, '同一 fingeprint 的 3 次观测应聚合成 1 行')

        rows = {r['fingerprint']: r for r in resp.data['results']}
        rep = rows[self.f1.fingerprint]
        self.assertEqual(rep['id'], self.f3.id, '代表行应为组内最新一次观测')
        self.assertEqual(rep['seen_count'], 3)
        self.assertEqual(rows[self.other.fingerprint]['seen_count'], 1)

    def test_group_first_seen_is_earliest_observation(self):
        """行级 first_seen_at 对代表行而言=最近一次观测时间，真正首次发现要另给。"""
        resp = self.client.get(LIST_URL)
        rep = next(r for r in resp.data['results'] if r['fingerprint'] == self.f1.fingerprint)

        self.assertEqual(parse_datetime(str(rep['group_first_seen_at'])), self.oldest)
        self.assertNotEqual(
            parse_datetime(str(rep['group_first_seen_at'])),
            parse_datetime(str(rep['first_seen_at'])),
            '代表行的 first_seen_at 是最近一次观测，不该等同首次发现',
        )

    def test_run_filter_returns_scan_snapshot_rows(self):
        """``?run=`` 是"这次扫描发现了什么" → 必须给**该次**的行，不做聚合。"""
        resp = self.client.get(f'{LIST_URL}?run={self.runs[1].id}')
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['id'], self.f2.id,
                         '扫描快照视图不能返回代表行（跨次聚合会破坏历史执行页）')
        # 非聚合路径下 seen_count 走回退查询，语义仍须正确
        self.assertEqual(resp.data['results'][0]['seen_count'], 3)

    def test_dedup_can_be_disabled_explicitly(self):
        resp = self.client.get(f'{LIST_URL}?dedup=0')
        self.assertEqual(resp.data['count'], 4, 'explicit dedup=0 应返回全部观测行')

    def test_history_row_detail_still_reachable(self):
        """去重只作用于列表：历史观测行的详情必须还能打开（加白/查证据要用）。"""
        resp = self.client.get(f'{LIST_URL}{self.f1.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['id'], self.f1.id)

    def test_severity_filter_applies_before_dedup(self):
        """先按行筛选、再聚合 —— 顺序反了这条问题会**整条消失**。

        fp1 最近一次是 low、上一次是 high：若先聚合（代表行=low）再筛 high，
        fp1 会被过滤掉；正确顺序下筛出的应是那条 high 观测。
        """
        resp = self.client.get(f'{LIST_URL}?severity=high')
        rows = {r['fingerprint']: r for r in resp.data['results']}
        self.assertIn(self.f1.fingerprint, rows,
                      '聚合若发生在筛选之前，代表行(low)会被 severity=high 过滤掉 → 整条消失')
        self.assertEqual(rows[self.f1.fingerprint]['id'], self.f2.id,
                         '筛选后 fp1 的代表行应是那条 high 观测')
        self.assertTrue(all(r['severity'] == SEVERITY_HIGH for r in resp.data['results']))

    # --- C5：PATCH status 作用域 ---

    def test_patch_status_applies_to_whole_fingerprint(self):
        """与 ignore 对称：改一行 = 改这个问题的所有观测，否则聚合视图里"改了没用"。"""
        resp = self.client.patch(f'{LIST_URL}{self.f1.id}/', {'status': 'fixed'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['findings_updated'], 3)
        self.assertEqual(
            Finding.objects.filter(fingerprint=self.f1.fingerprint, status='fixed').count(), 3)
        self.other.refresh_from_db()
        self.assertEqual(self.other.status, Finding.STATUS_OPEN, '不得波及同项目的其他问题')

    def test_patch_status_still_rejects_other_fields(self):
        resp = self.client.patch(
            f'{LIST_URL}{self.f1.id}/', {'status': 'fixed', 'title': 'hacked'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.f1.refresh_from_db()
        self.assertEqual(self.f1.title, 't', '指纹外字段不可被改写')

    def test_patch_status_warns_when_whitelist_still_effective(self):
        """白名单还在 → 下次扫描仍会落 ignored，必须提前告知（否则用户以为改好了）。"""
        FindingIgnore.objects.create(
            project=self.project, fingerprint=self.f1.fingerprint, reason='false_positive')
        resp = self.client.patch(f'{LIST_URL}{self.f1.id}/', {'status': 'fixed'}, format='json')
        self.assertIn('warning', resp.data)

    def test_patch_status_no_warning_after_whitelist_expired(self):
        FindingIgnore.objects.create(
            project=self.project, fingerprint=self.f1.fingerprint, reason='false_positive',
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        resp = self.client.patch(f'{LIST_URL}{self.f1.id}/', {'status': 'fixed'}, format='json')
        self.assertNotIn('warning', resp.data, '过期白名单不该再被当成"仍生效"')

    # --- C3：统计口径 ---

    def test_statistics_deduplicates_by_fingerprint(self):
        resp = self.client.get(STATS_URL)
        self.assertEqual(resp.data['total'], 2)
        self.assertEqual(resp.data['raw_total'], 4)
        self.assertIs(resp.data['dedup'], True)
        self.assertEqual(sum(resp.data['by_severity'].values()), 2,
                         'by_severity 必须在**聚合后**的集合上统计，否则与 total 对不上')

    def test_statistics_with_run_is_row_scope(self):
        resp = self.client.get(f'{STATS_URL}?run={self.runs[0].id}')
        self.assertEqual(resp.data['total'], 1)
        self.assertEqual(resp.data['raw_total'], 1)
        self.assertIs(resp.data['dedup'], False)

    def test_statistics_dedup_off_equals_raw_total(self):
        resp = self.client.get(f'{STATS_URL}?dedup=0')
        self.assertEqual(resp.data['total'], 4)
        self.assertEqual(resp.data['total'], resp.data['raw_total'])


@override_settings(TASK_RUNS_ROOT=tempfile.mkdtemp(prefix='testhub_ignore_'))
class WhitelistExpiryTests(APITestCase):
    """C2：白名单过期必须真的生效（历史 bug：``expired`` 属性全仓无人调用）。"""

    def setUp(self):
        self.user = User.objects.create_user('exp_u', password='x')
        self.project = Project.objects.create(name='exp-p', owner=self.user)
        self.run = ScanRun.objects.create(
            task=None, project=self.project, status=ScanRun.STATUS_SUCCESS)
        self.f1 = mk_finding(self.run, self.project, severity=SEVERITY_HIGH)
        self.f2 = mk_finding(self.run, self.project, severity=SEVERITY_LOW)
        self.client.force_authenticate(self.user)

    def test_effective_fingerprints_excludes_expired(self):
        FindingIgnore.objects.create(
            project=self.project, fingerprint='a' * 64, reason='false_positive')
        FindingIgnore.objects.create(
            project=self.project, fingerprint='b' * 64, reason='false_positive',
            expires_at=timezone.now() + timedelta(days=7))
        FindingIgnore.objects.create(
            project=self.project, fingerprint='c' * 64, reason='false_positive',
            expires_at=timezone.now() - timedelta(seconds=1))

        got = set(FindingIgnore.effective_fingerprints(self.project))
        self.assertEqual(got, {'a' * 64, 'b' * 64}, '已过期的白名单不得再被算作生效')

    def test_expired_property_and_effective_property(self):
        expired = FindingIgnore.objects.create(
            project=self.project, fingerprint='d' * 64, reason='accepted',
            expires_at=timezone.now() - timedelta(seconds=1))
        forever = FindingIgnore.objects.create(
            project=self.project, fingerprint='e' * 64, reason='accepted')
        self.assertTrue(expired.expired)
        self.assertFalse(expired.effective)
        self.assertFalse(forever.expired)
        self.assertTrue(forever.effective)

    def test_ignore_with_future_expiry_marks_findings(self):
        resp = self.client.post(
            f'{LIST_URL}{self.f1.id}/ignore/',
            {'reason': 'accepted', 'expires_at': (timezone.now() + timedelta(days=7)).isoformat()},
            format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertIs(resp.data['effective'], True)
        self.assertEqual(resp.data['findings_updated'], 2)
        self.f1.refresh_from_db()
        self.assertEqual(self.f1.status, Finding.STATUS_IGNORED)

    def test_ignore_with_past_expiry_does_not_hide_findings(self):
        """传了过去的过期时间 → 白名单当下就不生效，不能顺手把历史漏洞压成 ignored。"""
        resp = self.client.post(
            f'{LIST_URL}{self.f1.id}/ignore/',
            {'reason': 'accepted', 'expires_at': (timezone.now() - timedelta(days=1)).isoformat()},
            format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertIs(resp.data['effective'], False)
        self.assertEqual(resp.data['findings_updated'], 0)
        self.f1.refresh_from_db()
        self.assertEqual(self.f1.status, Finding.STATUS_OPEN,
                         '过期的白名单不该让漏洞凭空消失')

    def test_ignore_serializer_exposes_expiry_state(self):
        FindingIgnore.objects.create(
            project=self.project, fingerprint=self.f1.fingerprint, reason='accepted',
            expires_at=timezone.now() - timedelta(days=1))
        resp = self.client.get('/api/security-testing/finding-ignores/')
        self.assertEqual(resp.status_code, 200)
        row = resp.data['results'][0]
        self.assertTrue(row['expired'])
        self.assertFalse(row['effective'])

    def test_expiry_does_not_rewrite_historical_rows(self):
        """过期只影响**下次扫描是否压制**，不追溯改写历史行的状态（历史事实不篡改）。"""
        ignore = FindingIgnore.objects.create(
            project=self.project, fingerprint=self.f1.fingerprint, reason='accepted',
            expires_at=timezone.now() + timedelta(days=1))
        Finding.objects.filter(fingerprint=self.f1.fingerprint).update(
            status=Finding.STATUS_IGNORED)

        ignore.expires_at = timezone.now() - timedelta(seconds=1)
        ignore.save(update_fields=['expires_at'])

        self.assertEqual(list(FindingIgnore.effective_fingerprints(self.project)), [],
                         '到期后不得再算作生效')
        self.assertEqual(
            Finding.objects.filter(status=Finding.STATUS_IGNORED).count(), 2,
            '已落库的历史状态不该被过期动作追溯改写')

    def test_scan_does_not_suppress_expired_whitelist(self):
        """真链路：扫描落库时的状态判定必须按"生效中"的白名单。

        这是 C2 的**核心回归** —— 旧代码 ``filter(project=...)`` 不带过期过滤，
        到期后的白名单会永远压制新发现，且没有任何提示。
        """
        from .services import run_api_security_scan
        from .tests_api_security import _FakeResponse, _patch_send, _ScriptedSender
        from apps.api_testing.models import ApiCollection, ApiRequest
        from apps.projects.models import ProjectEnvironment
        from .models import ApiSecurityRule, ScanTask

        env = ProjectEnvironment.objects.create(
            project=self.project, name='e', base_url='http://127.0.0.1:8000')
        collection = ApiCollection.objects.create(name='c', project=self.project)
        api_request = ApiRequest.objects.create(
            collection=collection, name='搜索', method='GET', url='/api/search',
            params={'q': '1'}, headers={}, created_by=self.user)
        task = ScanTask.objects.create(
            project=self.project, name='api-task', target_type=ScanTask.TARGET_API,
            environment=env)
        rule = ApiSecurityRule.objects.get(
            category='sqli', name__startswith='SQL 注入 · 单引号闭合')

        def _mk_run():
            return ScanRun.objects.create(
                task=task, project=self.project, created_by=self.user,
                config_snapshot={
                    'target_type': 'api', 'engines': ['api_security'],
                    'api_request_ids': [api_request.id], 'environment_id': env.id,
                    'delay': 0, 'compare_baseline': True,
                    'allow_dangerous': False, 'allow_production': False,
                    'rule_ids': [rule.id],
                })

        def handler(kwargs):
            if (kwargs.get('params') or {}).get('q') != '1':
                return _FakeResponse(500, 'You have an error in your SQL syntax near')
            return _FakeResponse(200, '{"ok": true}')

        def scan():
            run = _mk_run()
            sender = _ScriptedSender(handler)
            with _patch_send(sender):
                run_api_security_scan(run)
            return Finding.objects.get(run=run)

        first = scan()
        self.assertEqual(first.status, Finding.STATUS_OPEN)
        fp = first.fingerprint

        # 生效中的白名单 → 下一次扫描直接落 ignored
        ignore = FindingIgnore.objects.create(
            project=self.project, fingerprint=fp, reason='false_positive',
            expires_at=timezone.now() + timedelta(days=7))
        self.assertEqual(scan().status, Finding.STATUS_IGNORED)

        # 到期后 → 不再压制
        ignore.expires_at = timezone.now() - timedelta(seconds=1)
        ignore.save(update_fields=['expires_at'])
        self.assertEqual(scan().status, Finding.STATUS_OPEN,
                         '已过期的白名单仍在压制漏洞（expires_at 形同虚设）')


class _FakeAdapter:
    """最小 adapter：不跑真子进程，把预置 payload 当作解析结果返回。"""

    target_types = ('code',)
    display = 'FakeEngine'
    timeout = 5

    def __init__(self, payload):
        self._payload = payload

    def available(self):
        return True, ''

    def build_command(self, cwd, config):
        return ['fake-engine']

    def scanned_files(self, stdout):
        return 1

    def parse_output(self, stdout):
        return list(self._payload)

    def output_parse_error(self, stdout):
        return ''


class _FakeRunner:
    """替掉 ``LongRunningTaskRunner``：只暴露 ``run_scan`` 真正用到的观测点。"""

    def __init__(self, cmd=None, run_dir=None, cwd=None, timeout=None,
                 on_event=None, stdout=''):
        self.process = object()
        self.status = lt.STATUS_SUCCESS
        self._stdout = stdout

    def start(self):
        pass

    def wait(self, timeout=None):
        return 0

    def cancel(self, graceful_timeout=None, reason=''):
        self.status = lt.STATUS_CANCELLED

    def stdout_text(self):
        return self._stdout


@override_settings(TASK_RUNS_ROOT=tempfile.mkdtemp(prefix='testhub_engwl_'))
class CodeEngineWhitelistTests(APITestCase):
    """C2 回归：**代码引擎**路径也必须按 ``expires_at`` 过滤白名单。

    历史缺陷：``run_scan`` 里的白名单快照是裸的 ``FindingIgnore.objects.filter(project=...)``，
    不带过期过滤 —— C2 当时只改到了接口安全路径（``run_api_security_scan``）。
    后果：代码扫描（semgrep/bandit/…）里「临时加白 7 天」到期后依旧永久压制新发现，
    静默、无告警、无痕迹；而 ``test_scan_does_not_suppress_expired_whitelist`` 只覆盖接口路径，
    所以这个缺口能一直躲过测试。

    两条用例（生效/过期各一）走的是**真 `run_scan` 主循环**，只把 adapter 与子进程换成假的
    —— 保证覆盖到"扫描落库时的状态判定"这一行，而不只是测 helper。
    """

    def setUp(self):
        self.user = User.objects.create_user('engwl_u', password='x')
        self.project = Project.objects.create(name='engwl-p', owner=self.user)
        self.rule_id, self.target, self.location = 'R1', 'a.py', 'a.py:1'
        self.fp = Finding.make_fingerprint('semgrep', self.rule_id, self.target, self.location)

    def _scan(self):
        from . import services

        payload = [{
            'engine': 'semgrep', 'rule_id': self.rule_id, 'severity': SEVERITY_HIGH,
            'title': 't', 'target': self.target, 'location': self.location,
        }]
        run = ScanRun.objects.create(
            task=None, project=self.project, status=ScanRun.STATUS_PENDING,
            config_snapshot={'target_type': 'code', 'engines': ['semgrep'], 'scan_path': '.'})
        with mock.patch.object(services, 'get_adapter', return_value=_FakeAdapter(payload)), \
                mock.patch.object(services, 'resolve_scan_dir', return_value='.'), \
                mock.patch.object(services.lt, 'LongRunningTaskRunner', _FakeRunner):
            result = services.run_scan(run)

        self.assertEqual(result['engine_status'].get('semgrep'), 'ok',
                         f'假引擎没跑成功，用例本身失效：{result}')
        return Finding.objects.get(run=run, fingerprint=self.fp)

    def test_expired_whitelist_does_not_suppress_code_engine_finding(self):
        FindingIgnore.objects.create(
            project=self.project, fingerprint=self.fp, reason='false_positive',
            expires_at=timezone.now() - timedelta(days=1))
        self.assertEqual(self._scan().status, Finding.STATUS_OPEN,
                         '代码引擎路径漏了过期过滤，过期白名单仍在压制新漏洞')

    def test_effective_whitelist_still_suppresses_code_engine_finding(self):
        FindingIgnore.objects.create(
            project=self.project, fingerprint=self.fp, reason='false_positive',
            expires_at=timezone.now() + timedelta(days=7))
        self.assertEqual(self._scan().status, Finding.STATUS_IGNORED)

    def test_both_scan_paths_share_one_whitelist_lookup(self):
        """两条扫描路径必须共用 ``_effective_ignore_fingerprints``。

        语义双写（各自写一份裸查询）正是本次缺陷的成因：改一处、漏一处，
        而两处的行为差异只在"白名单恰好过期"时才显形 —— 人工测试几乎撞不到。
        """
        import inspect

        from . import services

        for fn in (services.run_scan, services.run_api_security_scan):
            src = inspect.getsource(fn)
            self.assertNotIn('FindingIgnore.objects.filter', src,
                             f'{fn.__name__} 又绕开统一入口自己查白名单了')
            self.assertIn('_effective_ignore_fingerprints(', src,
                          f'{fn.__name__} 未使用统一的白名单查询入口')
