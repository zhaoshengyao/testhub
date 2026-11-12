# -*- coding: utf-8 -*-
"""性能测试模块单元测试。

约束：不联网、不起服务、不真跑 locust（CSV 解析用 fixture、命令生成只做字符串断言）。
"""
import csv
import io
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.projects.models import Project, ProjectEnvironment

from .baseline import build_trend, compare_runs
from .models import PerfBaseline, PerfMetricSample, PerfScenario, PerfScheduledTask, PerfTestRun
from .runner import PerfLaunchError, launch_perf_run
from .services import (
    build_locust_command,
    final_status,
    generate_form_locustfile,
    parse_duration,
    parse_history_row,
    parse_stats_csv,
    safe_float,
    safe_int,
)

User = get_user_model()


# --------------------------------------------------------------------------- #
# 数值 / 时长解析
# --------------------------------------------------------------------------- #

class NumericParsingTests(SimpleTestCase):
    def test_safe_float_n_a_and_empty(self):
        self.assertIsNone(safe_float('N/A'))
        self.assertIsNone(safe_float('  '))
        self.assertIsNone(safe_float(None))

    def test_safe_float_number(self):
        self.assertEqual(safe_float('123.45'), 123.45)
        self.assertEqual(safe_float(50), 50.0)

    def test_safe_int(self):
        self.assertEqual(safe_int('42'), 42)
        self.assertEqual(safe_int('N/A'), 0)
        self.assertEqual(safe_int(None, default=7), 7)

    def test_parse_duration(self):
        self.assertEqual(parse_duration('30s'), 30.0)
        self.assertEqual(parse_duration('1m'), 60.0)
        self.assertEqual(parse_duration('5m'), 300.0)
        self.assertEqual(parse_duration('1h'), 3600.0)
        self.assertEqual(parse_duration(30), 30.0)
        self.assertEqual(parse_duration(''), 0.0)


# --------------------------------------------------------------------------- #
# locustfile 生成
# --------------------------------------------------------------------------- #

class LocustfileGenerationTests(SimpleTestCase):
    def test_form_generates_httpuser_with_tasks(self):
        config = {
            'tasks': [
                {'name': '首页', 'method': 'GET', 'path': '/', 'weight': 3},
                {'name': '登录', 'method': 'POST', 'path': '/api/login',
                 'weight': 1, 'body': {'u': 'a'}},
            ]
        }
        source = generate_form_locustfile(config)
        self.assertIn('class FormUser(HttpUser)', source)
        self.assertIn('@task(3)', source)
        self.assertIn('@task(1)', source)
        self.assertIn('json=', source)  # POST 用 json
        self.assertIn('/api/login', source)

    def test_form_empty_tasks_raises(self):
        with self.assertRaises(ValueError):
            generate_form_locustfile({'tasks': []})

    def test_injection_is_escaped(self):
        """path/header 中的引号必须被转义，避免生成非法 Python 源码。"""
        config = {'tasks': [{'name': 'x', 'method': 'GET', 'path': '/a"b'}]}
        source = generate_form_locustfile(config)
        # 生成的源码应能被 Python 编译
        compile(source, '<locustfile>', 'exec')

    def test_default_method_is_get(self):
        config = {'tasks': [{'name': 'x', 'path': '/'}]}
        source = generate_form_locustfile(config)
        self.assertIn('"GET"', source)


# --------------------------------------------------------------------------- #
# 命令生成
# --------------------------------------------------------------------------- #

class CommandGenerationTests(SimpleTestCase):
    def test_build_locust_command(self):
        import sys
        cmd = build_locust_command(
            Path('/tmp/locustfile.py'), Path('/tmp/artifacts'),
            users=20, spawn_rate=5, run_time='1m', host='http://example.com',
        )
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1], '-m')
        self.assertIn('--headless', cmd)
        self.assertIn('-u', cmd)
        self.assertIn('20', cmd)
        self.assertIn('-r', cmd)
        self.assertIn('5', cmd)
        self.assertIn('--csv', cmd)
        self.assertNotIn('--csv-interval', cmd)  # locust 2.46 无此参数
        self.assertIn('--host', cmd)
        self.assertIn('http://example.com', cmd)
        # html 报告路径（Windows 下 Path→str 用反斜杠，只断言文件名与目录名）
        html_path = cmd[cmd.index('--html') + 1]
        self.assertIn('report.html', html_path)
        self.assertIn('artifacts', html_path)

    def test_build_locust_command_without_host(self):
        cmd = build_locust_command(
            Path('/tmp/l.py'), Path('/tmp/a'), 1, 1, '10s', host=None,
        )
        self.assertNotIn('--host', cmd)


# --------------------------------------------------------------------------- #
# CSV 解析
# --------------------------------------------------------------------------- #

def _history_row(**overrides):
    defaults = {
        'Timestamp': '1700000000', 'User Count': '10', 'Type': 'GET', 'Name': 'Aggregated',
        'Requests/s': '50.0', 'Failures/s': '0.0',
        '50%': '100', '66%': '110', '75%': '120', '80%': '130', '90%': '140',
        '95%': '150', '98%': '160', '99%': '170', '99.9%': '180', '99.99%': '190', '100%': '200',
        'Total Request Count': '500', 'Total Failure Count': '0',
        'Total Median Response Time': '120', 'Total Average Response Time': '130',
        'Total Min Response Time': '50', 'Total Max Response Time': '300',
        'Total Average Content Size': '1024',
    }
    defaults.update(overrides)
    return defaults


class HistoryRowParsingTests(SimpleTestCase):
    def test_aggregated_row_parsed(self):
        sample = parse_history_row(_history_row())
        self.assertIsNotNone(sample)
        self.assertEqual(sample['total_requests'], 500)
        self.assertEqual(sample['user_count'], 10)
        self.assertEqual(sample['rps'], 50.0)
        self.assertEqual(sample['p95'], 150.0)
        self.assertEqual(sample['fail_ratio'], 0.0)

    def test_endpoint_row_skipped(self):
        self.assertIsNone(parse_history_row(_history_row(Name='/api/x')))

    def test_n_a_percentiles_become_none(self):
        sample = parse_history_row(_history_row(**{'95%': 'N/A', '99%': 'N/A', 'Total Max Response Time': 'N/A'}))
        self.assertIsNone(sample['p95'])
        self.assertIsNone(sample['p99'])
        self.assertIsNone(sample['max_ms'])

    def test_fail_ratio_computed(self):
        sample = parse_history_row(_history_row(**{'Total Request Count': '100', 'Total Failure Count': '25'}))
        self.assertAlmostEqual(sample['fail_ratio'], 0.25)

    def test_fail_ratio_zero_division(self):
        sample = parse_history_row(_history_row(**{'Total Request Count': '0', 'Total Failure Count': '5'}))
        self.assertEqual(sample['fail_ratio'], 0.0)


class StatsCsvParsingTests(SimpleTestCase):
    def _write_stats_csv(self, rows):
        header = ['Type', 'Name', 'Request Count', 'Failure Count', 'Median Response Time',
                  'Average Response Time', 'Min Response Time', 'Max Response Time',
                  'Average Content Size', 'Requests/s', 'Failures/s', '50%', '66%', '75%',
                  '80%', '90%', '95%', '98%', '99%', '99.9%', '99.99%', '100%']
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        for r in rows:
            writer.writerow(r)
        p = Path(tempfile.mkdtemp()) / 'locust_stats.csv'
        p.write_text(buf.getvalue(), encoding='utf-8')
        return p

    def test_parse_stats_csv_aggregated_and_endpoints(self):
        p = self._write_stats_csv([
            ['GET', '/api/x', '300', '30', '100', '120', '50', '500', '1024', '30.0', '3.0',
             '100', '110', '120', '130', '140', '150', '160', '170', '180', '190', '200'],
            ['', 'Aggregated', '500', '50', '120', '130', '50', '500', '1024', '50.0', '5.0',
             '100', '110', '120', '130', '140', '150', '160', '170', '180', '190', '200'],
        ])
        summary = parse_stats_csv(p)
        self.assertEqual(summary['total_requests'], 500)
        self.assertEqual(summary['total_failures'], 50)
        self.assertAlmostEqual(summary['fail_ratio'], 0.1)
        self.assertEqual(summary['p95'], 150.0)
        self.assertEqual(len(summary['endpoints']), 1)
        self.assertEqual(summary['endpoints'][0]['name'], '/api/x')

    def test_parse_stats_csv_missing_file(self):
        summary = parse_stats_csv(Path(tempfile.mkdtemp()) / 'nope.csv')
        self.assertEqual(summary['total_requests'], 0)
        self.assertEqual(summary['endpoints'], [])


# --------------------------------------------------------------------------- #
# 最终状态映射（locust 退出码语义）
# --------------------------------------------------------------------------- #

class FinalStatusTests(SimpleTestCase):
    def _runner(self, status, returncode):
        return type('R', (), {'status': status, 'returncode': returncode})()

    def test_success(self):
        self.assertEqual(final_status(self._runner('success', 0)), 'success')

    def test_exit_1_with_failures_is_success(self):
        """locust 退出码 1 = 有失败请求但压测正常完成，失败程度由 fail_ratio 表达。"""
        self.assertEqual(final_status(self._runner('failed', 1)), 'success')

    def test_exit_2_is_failed(self):
        """退出码 2 = locustfile/参数错误，压测未完成。"""
        self.assertEqual(final_status(self._runner('failed', 2)), 'failed')

    def test_cancelled(self):
        self.assertEqual(final_status(self._runner('cancelled', -1)), 'cancelled')


# --------------------------------------------------------------------------- #
# 模型
# --------------------------------------------------------------------------- #

class ModelTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='perf_owner', password='x')
        self.project = Project.objects.create(name='压测项目', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://example.com',
        )

    def test_scenario_creation(self):
        scenario = PerfScenario.objects.create(
            project=self.project, name='首页压测', mode='form',
            # 只存引用：请求内容在执行时从接口库现读（2026-10-08 起）
            form_config={'tasks': [{'request_id': 1, 'weight': 1}], 'resolve_at': 'runtime'},
            created_by=self.owner,
        )
        self.assertEqual(scenario.default_users, 10)
        self.assertEqual(scenario.default_run_time, '1m')
        self.assertEqual(scenario.mode, 'form')

    def test_run_duration_and_artifacts(self):
        scenario = PerfScenario.objects.create(project=self.project, name='s')
        run = PerfTestRun.objects.create(
            scenario=scenario, project=self.project, environment=self.env,
            config={'users': 5, 'spawn_rate': 1, 'run_time': '10s', 'host': 'http://example.com'},
            status='pending', created_by=self.owner,
            artifacts={'html_report': '/x/report.html'},
        )
        self.assertEqual(run.duration, 0.0)
        self.assertEqual(run.scenario_name, 's')
        self.assertEqual(run.config['users'], 5)

    def test_sample_fail_ratio(self):
        from django.utils import timezone
        scenario = PerfScenario.objects.create(project=self.project, name='s')
        run = PerfTestRun.objects.create(
            scenario=scenario, project=self.project, status='running',
        )
        sample = PerfMetricSample.objects.create(
            run=run, ts=timezone.now(), user_count=10, rps=50.0, fail_rps=5.0,
            total_requests=100, total_failures=20, fail_ratio=0.2,
        )
        self.assertEqual(sample.fail_ratio, 0.2)


# --------------------------------------------------------------------------- #
# 权限过滤
# --------------------------------------------------------------------------- #

class PermissionFilterTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='perf_owner2', password='x')
        self.member = User.objects.create_user(username='perf_member', password='x')
        self.stranger = User.objects.create_user(username='perf_stranger', password='x')
        self.project = Project.objects.create(name='项目A', owner=self.owner)
        self.project.members.add(self.member)
        self.other_project = Project.objects.create(
            name='项目B', owner=self.stranger,
        )
        self.visible_scenario = PerfScenario.objects.create(
            project=self.project, name='可见场景', created_by=self.owner,
        )
        self.hidden_scenario = PerfScenario.objects.create(
            project=self.other_project, name='不可见场景', created_by=self.stranger,
        )

    def test_owner_sees_own_project_scenarios(self):
        self.client.force_authenticate(user=self.owner)
        resp = self.client.get('/api/perf-testing/scenarios/')
        self.assertEqual(resp.status_code, 200)
        names = [s['name'] for s in resp.data['results']]
        self.assertIn('可见场景', names)
        self.assertNotIn('不可见场景', names)

    def test_member_sees_project_scenarios(self):
        self.client.force_authenticate(user=self.member)
        resp = self.client.get('/api/perf-testing/scenarios/')
        names = [s['name'] for s in resp.data['results']]
        self.assertIn('可见场景', names)
        self.assertNotIn('不可见场景', names)

    def test_stranger_sees_nothing(self):
        self.client.force_authenticate(user=self.stranger)
        resp = self.client.get('/api/perf-testing/scenarios/')
        names = [s['name'] for s in resp.data['results']]
        self.assertNotIn('可见场景', names)

    def test_unauthenticated_rejected(self):
        resp = self.client.get('/api/perf-testing/scenarios/')
        self.assertIn(resp.status_code, (401, 403))


# --------------------------------------------------------------------------- #
# 执行触发（不真跑 locust，只验证任务投递与 R10 并发校验）
# --------------------------------------------------------------------------- #

class ExecuteTriggerTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='perf_owner3', password='x')
        self.project = Project.objects.create(name='项目C', owner=self.owner)
        # 表单模式的压测路径是接口 URL 的相对部分，host 必须由环境提供 → 执行必选环境
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://example.com',
        )
        # 场景只存引用；请求内容在执行时从接口库现读 → 夹具必须给一个真实接口
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.api_request = ApiRequest.objects.create(
            collection=self.collection, name='首页', method='GET', url='http://a.com/',
            headers={}, params={}, body={'type': 'none', 'data': {}},
            auth={}, assertions=[], created_by=self.owner,
        )
        self.scenario = PerfScenario.objects.create(
            project=self.project, name='场景', mode='form',
            form_config={'tasks': [{'request_id': self.api_request.id, 'weight': 1}]},
            created_by=self.owner,
        )

    def test_execute_creates_pending_run(self):
        from unittest import mock
        self.client.force_authenticate(user=self.owner)
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async') as dispatch:
            resp = self.client.post(
                f'/api/perf-testing/scenarios/{self.scenario.id}/execute/',
                {'users': 5, 'spawn_rate': 1, 'run_time': '10s',
                 'environment_id': self.env.id},
                format='json',
            )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'pending')
        self.assertTrue(dispatch.called)
        # R14：派发时必须带上硬上限（Windows 下不可靠，仅作兜底，但不能遗漏）
        kwargs = dispatch.call_args.kwargs
        self.assertIn('soft_time_limit', kwargs)
        self.assertIn('time_limit', kwargs)
        self.assertLess(kwargs['soft_time_limit'], kwargs['time_limit'])
        run = PerfTestRun.objects.get(id=resp.data['id'])
        self.assertEqual(run.config['users'], 5)

    def test_execute_blocks_concurrent_running(self):
        from unittest import mock
        PerfTestRun.objects.create(
            scenario=self.scenario, project=self.project, status='running',
            config={'users': 1, 'spawn_rate': 1, 'run_time': '10s'},
        )
        self.client.force_authenticate(user=self.owner)
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async') as dispatch:
            resp = self.client.post(
                f'/api/perf-testing/scenarios/{self.scenario.id}/execute/',
                {'environment_id': self.env.id}, format='json',
            )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(dispatch.called)

    def test_execute_form_mode_requires_environment(self):
        """表单模式不选环境 → 明确 400。

        压测路径取自接口的相对路径，没有环境就没有 host；旧行为会让 locust 报
        "host is required" 或把请求打到接口里写死的地址（静默打错目标）。
        """
        from unittest import mock
        self.client.force_authenticate(user=self.owner)
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async') as dispatch:
            resp = self.client.post(
                f'/api/perf-testing/scenarios/{self.scenario.id}/execute/',
                {'users': 1, 'spawn_rate': 1, 'run_time': '10s'}, format='json',
            )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('环境', resp.data['detail'])
        self.assertFalse(dispatch.called)

    def test_execute_passes_environment_variables_for_placeholder(self):
        """执行快照里要带上环境变量 —— 接口里的 ``{{var}}`` 靠它解析。"""
        from unittest import mock
        self.env.variables = {'token': 'abc123'}
        self.env.save(update_fields=['variables'])
        self.client.force_authenticate(user=self.owner)
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async'):
            resp = self.client.post(
                f'/api/perf-testing/scenarios/{self.scenario.id}/execute/',
                {'environment_id': self.env.id}, format='json',
            )
        self.assertEqual(resp.status_code, 201)
        run = PerfTestRun.objects.get(id=resp.data['id'])
        self.assertEqual(run.config['variables']['token'], 'abc123')
        self.assertEqual(run.config['variables']['base_url'], 'http://example.com')


class LiveInterfaceFollowTests(APITestCase):
    """「压测永远跟着接口走」：场景只存引用，执行时现读接口最新定义。

    这是 2026-10-08 的语义决策 —— 接口在「接口管理」里改了/删了，压测自动跟随；
    代价（历史不可追溯）由 ``run.config['form_config']`` 的解析快照补回来。
    """

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_live', password='x')
        self.project = Project.objects.create(name='跟随项目', owner=self.owner)
        self.other = Project.objects.create(name='别的项目', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://example.com',
        )
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.other_collection = ApiCollection.objects.create(name='c2', project=self.other)
        self.api_request = ApiRequest.objects.create(
            collection=self.collection, name='列表', method='GET',
            url='http://192.168.2.80:9091/v1/users', headers={'x-a': '1'},
            params={}, body={'type': 'none', 'data': {}},
            auth={}, assertions=[], created_by=self.owner,
        )
        self.scenario = PerfScenario.objects.create(
            project=self.project, name='场景', mode='form',
            form_config={'tasks': [{'request_id': self.api_request.id, 'weight': 3}]},
            created_by=self.owner,
        )
        self.client.force_authenticate(user=self.owner)

    def _execute(self):
        from unittest import mock
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async'):
            return self.client.post(
                f'/api/perf-testing/scenarios/{self.scenario.id}/execute/',
                {'environment_id': self.env.id}, format='json',
            )

    def _stored_refs(self):
        self.scenario.refresh_from_db()
        return self.scenario.form_config['tasks']

    def test_editing_interface_changes_next_run(self):
        """改了接口的 URL/方法/请求头 → 下一次执行立刻用新的（不重新保存场景）。"""
        self.api_request.url = 'http://192.168.2.80:9091/v2/orders?from=app'
        self.api_request.method = 'POST'
        self.api_request.headers = {'x-b': '2'}
        self.api_request.save()

        resp = self._execute()
        self.assertEqual(resp.status_code, 201, resp.data)
        task = PerfTestRun.objects.get(id=resp.data['id']).config['form_config']['tasks'][0]
        self.assertEqual(task['method'], 'POST')
        self.assertEqual(task['path'], '/v2/orders')     # 新路径 + host 已剥
        self.assertEqual(task['query'], {'from': 'app'})
        self.assertEqual(task['headers'], {'x-b': '2'})

    def test_scenario_keeps_only_refs(self):
        """场景里绝不能出现 method/path —— 否则又变成"第二份定义"。"""
        refs = self._stored_refs()
        self.assertEqual(refs, [{'request_id': self.api_request.id, 'weight': 3}])
        # 走一次正常保存（PATCH）后，落库结构完全由 store_form_config 产出
        resp = self.client.patch(
            f'/api/perf-testing/scenarios/{self.scenario.id}/',
            {'form_config': {'tasks': [{'request_id': self.api_request.id, 'weight': 3}]}},
            format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.scenario.refresh_from_db()
        self.assertEqual(self.scenario.form_config['tasks'],
                         [{'request_id': self.api_request.id, 'weight': 3}])
        self.assertEqual(self.scenario.form_config['resolve_at'], 'runtime')
        self.assertNotIn('method', self.scenario.form_config['tasks'][0])
        self.assertNotIn('path', self.scenario.form_config['tasks'][0])

    def test_run_records_resolved_snapshot_for_traceability(self):
        """执行记录里同时留"解析出的快照"和"引用"，单次压测仍可自证。"""
        resp = self._execute()
        config = PerfTestRun.objects.get(id=resp.data['id']).config
        self.assertEqual(config['form_config']['tasks'][0]['path'], '/v1/users')
        self.assertEqual(config['form_config']['source'], 'api_testing.ApiRequest')
        self.assertIn('snapshot_at', config['form_config'])
        self.assertEqual(config['form_config_refs']['tasks'][0]['request_id'],
                         self.api_request.id)

    def test_deleted_interface_blocks_execution(self):
        """接口被删 → 明确 400，绝不拿旧快照照跑。"""
        request_id = self.api_request.id
        self.api_request.delete()
        resp = self._execute()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不可用', resp.data['detail'])
        self.assertIn(str(request_id), resp.data['detail'])
        self.assertFalse(PerfTestRun.objects.exists())

    def test_interface_moved_to_other_project_blocks_execution(self):
        """接口被移到别的项目 → 项目隔离仍然生效。"""
        self.api_request.collection = self.other_collection
        self.api_request.save(update_fields=['collection'])
        resp = self._execute()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不可用', resp.data['detail'])

    def test_interface_gaining_unsupported_capability_blocks_execution(self):
        """接口新增了暂不支持的能力（如 binary 请求体）→ 执行前拦下并说明原因。"""
        self.api_request.body = {'type': 'binary', 'data': 'x'}
        self.api_request.save(update_fields=['body'])
        resp = self._execute()
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不可用', resp.data['detail'])
        self.assertIn('请求体类型', resp.data['detail'])

    def test_create_rejects_unsupported_capability_fail_fast(self):
        """保存阶段仍跑能力边界校验 —— 让用户当场看到，而不是等点执行。"""
        from apps.api_testing.models import ApiRequest
        weird = ApiRequest.objects.create(
            collection=self.collection, name='上传', method='POST', url='/upload',
            headers={}, params={}, body={'type': 'binary', 'data': 'x'},
            auth={}, assertions=[], created_by=self.owner)
        resp = self.client.post('/api/perf-testing/scenarios/', {
            'project': self.project.id, 'name': '新场景', 'mode': 'form',
            'form_config': {'tasks': [{'request_id': weird.id}]},
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('上传', str(resp.data))

    def test_script_mode_is_untouched_by_live_resolution(self):
        """脚本模式没有引用可解析，config 原样沿用场景的 form_config。"""
        from unittest import mock
        scripted = PerfScenario.objects.create(
            project=self.project, name='脚本场景', mode='script',
            locustfile='from locust import HttpUser\nclass U(HttpUser):\n    pass\n',
            form_config={}, created_by=self.owner)
        with mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async'):
            resp = self.client.post(
                f'/api/perf-testing/scenarios/{scripted.id}/execute/',
                {'environment_id': self.env.id}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(PerfTestRun.objects.get(id=resp.data['id']).config['form_config'], {})


# --------------------------------------------------------------------------- #
# 接口快照：压测不能自建接口，只能从项目接口列表选（2026-09-15 需求）
# --------------------------------------------------------------------------- #

class ApiSnapshotTests(APITestCase):
    """归一规则单测（URL 拆解 / 头 / 参数 / 体 / 鉴权 / 断言）。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_snap', password='x')
        self.project = Project.objects.create(name='快照项目', owner=self.owner)
        self.other = Project.objects.create(name='别的项目', owner=self.owner)
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.collection = ApiCollection.objects.create(name='默认集合', project=self.project)
        self.other_collection = ApiCollection.objects.create(name='别处', project=self.other)

    def _mk(self, **kwargs):
        from apps.api_testing.models import ApiRequest
        data = {
            'collection': self.collection, 'name': '登录', 'method': 'POST',
            'url': 'http://192.168.2.80:9091/prod-api/auth/login',
            'headers': {'content-type': 'application/json'},
            'params': {}, 'body': {'type': 'none', 'data': {}},
            'auth': {}, 'assertions': [], 'created_by': self.owner,
        }
        data.update(kwargs)
        return ApiRequest.objects.create(**data)

    def test_url_absolute_host_is_stripped(self):
        """接口 URL 是绝对地址时必须只留路径 —— 否则 locust 会忽略 --host。"""
        from .api_snapshot import split_url
        path, query = split_url('http://192.168.2.80:9091/prod-api/auth/me')
        self.assertEqual(path, '/prod-api/auth/me')
        self.assertEqual(query, {})

    def test_url_query_is_split_out(self):
        from .api_snapshot import split_url
        path, query = split_url('http://h:9091/prod-api/system/dict/public?type=OPP_STAGE')
        self.assertEqual(path, '/prod-api/system/dict/public')
        self.assertEqual(query, {'type': 'OPP_STAGE'})

    def test_url_relative_kept_as_path(self):
        from .api_snapshot import split_url
        self.assertEqual(split_url('/api/users')[0], '/api/users')
        self.assertEqual(split_url('')[0], '/')

    def test_pairs_list_and_dict(self):
        from .api_snapshot import normalize_pairs
        self.assertEqual(
            normalize_pairs([{'key': 'a', 'value': '1', 'enabled': True},
                             {'key': 'b', 'value': '2', 'enabled': False}]),
            {'a': '1'})
        self.assertEqual(normalize_pairs({'x': 1, 'y': None}), {'x': 1, 'y': ''})
        self.assertEqual(normalize_pairs(None), {})

    def test_body_json_string_is_parsed(self):
        """body 是 {type, data}，且 json 的 data 是字符串 —— 必须解析出来。"""
        from .api_snapshot import normalize_body
        got = normalize_body({'type': 'json', 'data': '{"username":"admin"}'})
        self.assertEqual(got, {'kind': 'json', 'data': {'username': 'admin'}})

    def test_body_none_and_form_and_unsupported(self):
        from .api_snapshot import normalize_body
        self.assertEqual(normalize_body({'type': 'none', 'data': {}})['kind'], 'none')
        self.assertEqual(
            normalize_body({'type': 'x-www-form-urlencoded', 'data': {'a': '1'}})['kind'], 'form')
        self.assertEqual(normalize_body({'type': 'binary', 'data': 'x'})['kind'], 'unsupported')

    def test_auth_bearer_and_apikey_and_unsupported(self):
        from .api_snapshot import normalize_auth
        self.assertEqual(normalize_auth({'type': 'bearer', 'config': {'token': 't'}})[0],
                         {'type': 'bearer', 'token': 't'})
        self.assertEqual(normalize_auth({'type': 'apikey', 'config': {'key': 'k', 'value': 'v'}})[0]['in'],
                         'header')
        _, problems = normalize_auth({'type': 'oauth2', 'config': {}})
        self.assertTrue(problems)

    def test_build_task_snapshot_carries_request_id_and_weight(self):
        from .api_snapshot import build_task_snapshot
        req = self._mk(body={'type': 'json', 'data': '{"a":1}'},
                       assertions=[{'type': 'status_code', 'expected': 200, 'enabled': True}])
        task, problems = build_task_snapshot(req, 3)
        self.assertEqual(problems, [])
        self.assertEqual(task['request_id'], req.id)
        self.assertEqual(task['weight'], 3)
        self.assertEqual(task['path'], '/prod-api/auth/login')
        self.assertEqual(task['body']['kind'], 'json')
        self.assertEqual(task['assertions'][0]['type'], 'status_code')

    def test_weight_is_clamped(self):
        from .api_snapshot import build_task_snapshot
        req = self._mk()
        self.assertEqual(build_task_snapshot(req, 0)[0]['weight'], 1)
        self.assertEqual(build_task_snapshot(req, 999)[0]['weight'], 100)
        self.assertEqual(build_task_snapshot(req, 'x')[0]['weight'], 1)

    def test_extractors_are_rejected_with_reason(self):
        """提取器没有"顺序流"语义 → 明确报错，不静默降级。"""
        from .api_snapshot import build_task_snapshot
        req = self._mk(extractors=[{'type': 'json_path', 'expression': '$.token', 'enabled': True}])
        _, problems = build_task_snapshot(req)
        self.assertTrue(any('提取器' in p for p in problems), problems)


class RebuildFormConfigTests(APITestCase):
    """``rebuild_form_config`` 是"不能自建接口"的服务端权威。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_rebuild', password='x')
        self.project = Project.objects.create(name='权威项目', owner=self.owner)
        self.other = Project.objects.create(name='他人项目', owner=self.owner)
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.col1 = ApiCollection.objects.create(name='c1', project=self.project)
        self.col2 = ApiCollection.objects.create(name='c2', project=self.other)
        self.req = ApiRequest.objects.create(
            collection=self.col1, name='列表', method='GET',
            url='http://10.0.0.1:8080/api/users', headers={'x-a': '1'},
            params={'page': '1'}, body={'type': 'none', 'data': {}},
            auth={}, assertions=[], created_by=self.owner)

    def test_missing_request_id_is_rejected(self):
        from .api_snapshot import rebuild_form_config
        with self.assertRaises(ValueError) as ctx:
            rebuild_form_config(self.project.id, [{'method': 'GET', 'path': '/evil'}])
        self.assertIn('request_id', str(ctx.exception))

    def test_foreign_project_request_is_rejected(self):
        """接口必须属于本场景的项目 —— 项目隔离。"""
        from .api_snapshot import rebuild_form_config
        from apps.api_testing.models import ApiRequest
        foreign = ApiRequest.objects.create(
            collection=self.col2, name='别人的接口', method='GET', url='/x',
            headers={}, params={}, body={'type': 'none', 'data': {}},
            auth={}, assertions=[], created_by=self.owner)
        with self.assertRaises(ValueError) as ctx:
            rebuild_form_config(self.project.id, [{'request_id': foreign.id}])
        self.assertIn('不属于该项目', str(ctx.exception))

    def test_duplicate_request_is_rejected(self):
        from .api_snapshot import rebuild_form_config
        with self.assertRaises(ValueError) as ctx:
            rebuild_form_config(self.project.id,
                                [{'request_id': self.req.id}, {'request_id': self.req.id}])
        self.assertIn('重复', str(ctx.exception))

    def test_client_supplied_method_path_is_ignored(self):
        """用户诉求的核心：压测不能自建接口 —— 伪造 method/path/headers 一律不生效。"""
        from .api_snapshot import rebuild_form_config
        config = rebuild_form_config(self.project.id, [{
            'request_id': self.req.id, 'weight': 2,
            'method': 'DELETE', 'path': '/evil/path',
            'headers': {'x-evil': '1'}, 'body': {'kind': 'json', 'data': {'hack': 1}},
        }])
        task = config['tasks'][0]
        self.assertEqual(task['method'], 'GET')            # 来自接口记录
        self.assertEqual(task['path'], '/api/users')       # 来自接口 URL（已剥 host）
        self.assertEqual(task['headers'], {'x-a': '1'})
        self.assertEqual(task['body']['kind'], 'none')
        self.assertEqual(task['weight'], 2)                # 权重是压测侧自己的参数
        self.assertEqual(config['source'], 'api_testing.ApiRequest')

    def test_empty_tasks_rejected(self):
        from .api_snapshot import rebuild_form_config
        with self.assertRaises(ValueError):
            rebuild_form_config(self.project.id, [])

    def test_store_form_config_keeps_refs_only(self):
        """落库结构：只有 request_id + weight，明确标记"执行时解析"。"""
        from .api_snapshot import store_form_config
        stored = store_form_config(self.project.id, [
            {'request_id': self.req.id, 'weight': 200, 'method': 'DELETE', 'path': '/evil'}])
        self.assertEqual(stored['tasks'], [{'request_id': self.req.id, 'weight': 100}])  # 权重夹到上限
        self.assertEqual(stored['resolve_at'], 'runtime')
        self.assertEqual(stored['source'], 'api_testing.ApiRequest')
        self.assertNotIn('snapshot_at', stored)   # 保存阶段不产快照

    def test_store_form_config_fails_fast_on_unsupported_capability(self):
        """保存时就报错，别等到点执行才发现这个接口压不了。"""
        from .api_snapshot import store_form_config
        from apps.api_testing.models import ApiRequest
        weird = ApiRequest.objects.create(
            collection=self.col1, name='上传', method='POST', url='/upload',
            headers={}, params={}, body={'type': 'binary', 'data': 'x'},
            auth={}, assertions=[], created_by=self.owner)
        with self.assertRaises(ValueError) as ctx:
            store_form_config(self.project.id, [{'request_id': weird.id}])
        self.assertIn('上传', str(ctx.exception))

    def test_store_form_config_rejects_foreign_and_duplicate(self):
        from .api_snapshot import store_form_config
        with self.assertRaises(ValueError) as ctx:
            store_form_config(self.project.id, [{'request_id': 999999}])
        self.assertIn('不属于该项目', str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            store_form_config(self.project.id,
                              [{'request_id': self.req.id}, {'request_id': self.req.id}])
        self.assertIn('重复', str(ctx.exception))


class ScenarioApiRequestSourceTests(APITestCase):
    """接口层：保存走服务端重建 + 预览端点。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_api_src', password='x')
        self.project = Project.objects.create(name='接口来源项目', owner=self.owner)
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.req = ApiRequest.objects.create(
            collection=self.collection, name='登录', method='POST',
            url='http://192.168.2.80:9091/prod-api/auth/login',
            headers={'content-type': 'application/json'},
            params={}, body={'type': 'json', 'data': '{"username":"admin"}'},
            auth={'type': 'bearer', 'config': {'token': 'tk'}},
            assertions=[{'type': 'status_code', 'expected': 200, 'enabled': True}],
            created_by=self.owner)
        self.client.force_authenticate(user=self.owner)

    def _payload(self, tasks):
        return {'project': self.project.id, 'name': '场景', 'mode': 'form',
                'form_config': {'tasks': tasks}}

    def test_create_stores_only_refs_not_snapshot(self):
        """保存只落引用 —— 请求内容在执行时现读，所以"压测永远跟着接口走"。

        同时证明**客户端传的定义字段被忽略**：payload 里塞了 method/path/headers，
        落库的 tasks 里根本不该出现这些键。
        """
        resp = self.client.post('/api/perf-testing/scenarios/', self._payload(
            [{'request_id': self.req.id, 'weight': 5, 'method': 'DELETE',
              'path': '/fake', 'headers': {'x-evil': '1'}}]),
            format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        tasks = resp.data['form_config']['tasks']
        self.assertEqual(tasks, [{'request_id': self.req.id, 'weight': 5}])
        self.assertEqual(resp.data['form_config']['resolve_at'], 'runtime')
        # 快照键一个都不该有（否则又变成"第二份接口定义"）
        for leaked in ('method', 'path', 'headers', 'body', 'auth', 'assertions'):
            self.assertNotIn(leaked, tasks[0])

    def test_update_also_stores_only_refs(self):
        resp = self.client.post('/api/perf-testing/scenarios/', self._payload(
            [{'request_id': self.req.id, 'weight': 1}]), format='json')
        scenario_id = resp.data['id']
        resp = self.client.patch(
            f'/api/perf-testing/scenarios/{scenario_id}/',
            {'form_config': {'tasks': [{'request_id': self.req.id, 'weight': 9}]}},
            format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['form_config']['tasks'],
                         [{'request_id': self.req.id, 'weight': 9}])

    def test_create_without_request_id_is_400(self):
        resp = self.client.post('/api/perf-testing/scenarios/', self._payload(
            [{'method': 'GET', 'path': '/'}]), format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('request_id', str(resp.data))

    def test_preview_tasks_returns_normalized_snapshot(self):
        resp = self.client.post('/api/perf-testing/scenarios/preview_tasks/',
                                {'project': self.project.id,
                                 'tasks': [{'request_id': self.req.id, 'weight': 1}]},
                                format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        task = resp.data['tasks'][0]
        self.assertEqual(task['path'], '/prod-api/auth/login')
        self.assertEqual(task['assertions'][0]['expected'], 200)

    def test_preview_tasks_reports_unsupported_capability(self):
        from apps.api_testing.models import ApiRequest
        weird = ApiRequest.objects.create(
            collection=self.collection, name='上传', method='POST', url='/upload',
            headers={}, params={}, body={'type': 'binary', 'data': 'x'},
            auth={}, assertions=[], created_by=self.owner)
        resp = self.client.post('/api/perf-testing/scenarios/preview_tasks/',
                                {'project': self.project.id,
                                 'tasks': [{'request_id': weird.id}]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('上传', resp.data['detail'])


class GeneratedLocustfileTests(SimpleTestCase):
    """生成的 locustfile 必须可编译，且把接口定义真正带进去。"""

    def _task(self, **kwargs):
        task = {
            'request_id': 1, 'name': '登录', 'method': 'POST',
            'path': '/prod-api/auth/login', 'query': {'page': '1'},
            'headers': {'content-type': 'application/json'},
            'body': {'kind': 'json', 'data': {'username': 'admin'}},
            'auth': None, 'assertions': [], 'weight': 2,
        }
        task.update(kwargs)
        return task

    def test_headers_query_body_are_passed(self):
        source = generate_form_locustfile({'tasks': [self._task()]})
        compile(source, '<locustfile>', 'exec')
        self.assertIn('"content-type": "application/json"', source)
        self.assertIn('"page": "1"', source)
        self.assertIn('json={"username": "admin"}', source)
        self.assertIn('@task(2)', source)

    def test_form_and_raw_body_kinds(self):
        form = generate_form_locustfile({'tasks': [self._task(body={'kind': 'form', 'data': {'a': '1'}})]})
        self.assertIn('data={"a": "1"}', form)
        raw = generate_form_locustfile({'tasks': [self._task(body={'kind': 'raw', 'data': 'hello'})]})
        self.assertIn('data="hello"', raw)

    def test_bearer_auth_becomes_authorization_header(self):
        source = generate_form_locustfile(
            {'tasks': [self._task(auth={'type': 'bearer', 'token': 'tk'})]})
        self.assertIn('"Authorization": "Bearer tk"', source)

    def test_basic_auth_is_passed_as_tuple(self):
        source = generate_form_locustfile(
            {'tasks': [self._task(auth={'type': 'basic', 'username': 'u', 'password': 'p'})]})
        self.assertIn('auth=("u", "p")', source)
        compile(source, '<locustfile>', 'exec')

    def test_apikey_in_query(self):
        source = generate_form_locustfile(
            {'tasks': [self._task(auth={'type': 'apikey', 'key': 'k', 'value': 'v', 'in': 'query'})]})
        self.assertIn('"k": "v"', source)

    def test_assertions_use_shared_evaluator(self):
        """断言判定复用 api_testing 的 execute_assertions（不另写一套）。"""
        source = generate_form_locustfile({'tasks': [self._task(assertions=[
            {'type': 'status_code', 'name': 'status_code', 'expected': 200}])]})
        compile(source, '<locustfile>', 'exec')
        self.assertIn('def execute_assertions(', source)
        self.assertIn('_check_assertions(resp,', source)
        self.assertIn('catch_response=True', source)

    def test_placeholder_is_resolved_from_variables(self):
        source = generate_form_locustfile(
            {'tasks': [self._task(headers={'Authorization': 'Bearer {{token}}'})]},
            variables={'token': 'abc123'})
        self.assertIn('"Authorization": "Bearer abc123"', source)

    def test_unresolved_placeholder_fails_loudly(self):
        """解析不出来必须报错：静默发出字面量 {{token}} 只会得到一堆 401。"""
        with self.assertRaises(ValueError) as ctx:
            generate_form_locustfile(
                {'tasks': [self._task(headers={'Authorization': 'Bearer {{token}}'})]},
                variables={})
        self.assertIn('token', str(ctx.exception))
        self.assertIn('提取器', str(ctx.exception))

    def test_legacy_task_without_snapshot_fields_still_compiles(self):
        """兼容旧结构（无 query/headers/body）：生成结果必须仍是合法 Python。"""
        source = generate_form_locustfile({'tasks': [{'method': 'GET', 'path': '/x', 'weight': 1}]})
        compile(source, '<locustfile>', 'exec')
        self.assertIn('self.client.request("GET", "/x")', source)


# --------------------------------------------------------------------------- #
# P4-a：定时调度
#
# 覆盖 docs/P4性能调度与基线_实施方案_2026-10-09.md §7 的 1~6 与 11~12 条。
# 不真跑 locust：派发一律 mock，只验证「什么情况下建 run、什么情况下跳过」。
# --------------------------------------------------------------------------- #

def _patch_dispatch():
    """派发口统一 mock 在 **runner** 上。

    ⚠️ 执行逻辑已从 ``views`` 搬到 ``runner``，mock 目标必须跟着搬 ——
    否则 ``assertTrue(dispatch.called)`` 会因为"补丁打在没人用的名字上"而失败
    （而失败原因看起来很莫名其妙）。
    """
    return mock.patch('apps.perf_testing.runner.run_perf_test_task.apply_async')


class PerfScheduledTaskModelTests(TestCase):
    """``calculate_next_run`` / ``should_run_now`` 的边界。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_sched_model', password='x')
        self.project = Project.objects.create(name='定时模型项目', owner=self.owner)
        self.scenario = PerfScenario.objects.create(
            project=self.project, name='场景', mode='script',
            locustfile='from locust import HttpUser\n', created_by=self.owner)

    def _task(self, **kwargs):
        data = {
            'project': self.project, 'name': 't', 'scenario': self.scenario,
            'created_by': self.owner,
        }
        data.update(kwargs)
        return PerfScheduledTask(**data)

    def test_cron_returns_next_occurrence(self):
        task = self._task(trigger_type='CRON', cron_expression='0 3 * * *')
        nxt = task.calculate_next_run()
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt.hour, 3)
        self.assertGreater(nxt, timezone.now())

    def test_invalid_cron_returns_none_and_warns(self):
        """无效 CRON 必须**留日志**（静默返回 None 会让任务消失且无人知道）。"""
        task = self._task(trigger_type='CRON', cron_expression='这不是cron')
        with self.assertLogs('apps.perf_testing.models', level='WARNING') as ctx:
            self.assertIsNone(task.calculate_next_run())
        self.assertIn('CRON', ctx.output[0])

    def test_interval_adds_seconds(self):
        task = self._task(trigger_type='INTERVAL', interval_seconds=120)
        delta = (task.calculate_next_run() - timezone.now()).total_seconds()
        self.assertAlmostEqual(delta, 120, delta=5)

    def test_once_future_and_past(self):
        future = self._task(trigger_type='ONCE', execute_at=timezone.now() + timedelta(hours=1))
        self.assertIsNotNone(future.calculate_next_run())
        past = self._task(trigger_type='ONCE', execute_at=timezone.now() - timedelta(hours=1))
        self.assertIsNone(past.calculate_next_run())

    def test_should_run_now_requires_active_and_due(self):
        now = timezone.now()
        # 非 ACTIVE → False
        self.assertFalse(self._task(status='PAUSED', next_run_time=now - timedelta(seconds=1)).should_run_now())
        # 无 next_run_time → False（这是"任务永不触发"的静默坑，必须钉死语义）
        self.assertFalse(self._task(next_run_time=None).should_run_now())
        # 未到点 → False
        self.assertFalse(self._task(next_run_time=now + timedelta(hours=1)).should_run_now())
        # 已到点 → True
        self.assertTrue(self._task(next_run_time=now - timedelta(seconds=1)).should_run_now())


class _ScheduledTaskFixture(APITestCase):
    """共享夹具：一个可控项目 + 表单场景（引用一条真实接口）。"""

    def setUp(self):
        from apps.api_testing.models import ApiCollection, ApiRequest

        self.owner = User.objects.create_user(username='perf_sched_owner', password='x')
        self.project = Project.objects.create(name='定时项目', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://example.com')
        self.collection = ApiCollection.objects.create(name='c', project=self.project)
        self.api_request = ApiRequest.objects.create(
            collection=self.collection, name='首页', method='GET', url='http://a.com/',
            headers={}, params={}, body={'type': 'none', 'data': {}},
            auth={}, assertions=[], created_by=self.owner)
        self.scenario = PerfScenario.objects.create(
            project=self.project, name='场景', mode='form',
            form_config={'tasks': [{'request_id': self.api_request.id, 'weight': 1}]},
            default_users=10, default_spawn_rate=2, default_run_time='1m',
            created_by=self.owner)

    def make_task(self, **kwargs):
        data = {
            'project': self.project, 'name': '夜跑回归', 'scenario': self.scenario,
            'environment': self.env, 'trigger_type': 'INTERVAL', 'interval_seconds': 3600,
            'created_by': self.owner,
        }
        data.update(kwargs)
        return PerfScheduledTask.objects.create(**data)

    def run_perf_scheduler(self):
        """直接调调度方法（不走 ``call_command``）—— 避免顺手跑起维护作业与状态文件写盘。"""
        from apps.core.management.commands.run_all_scheduled_tasks import Command
        cmd = Command(stdout=io.StringIO(), no_color=True)
        return cmd.schedule_perf_tasks()


class PerfScheduledTaskApiTests(_ScheduledTaskFixture):
    """``next_run_time`` 初始化（R11）+ 字段校验（§7-3 / §7-12）。"""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=self.owner)
        self.url = '/api/perf-testing/scheduled-tasks/'

    def payload(self, **over):
        data = {
            'project': self.project.id, 'name': '夜跑回归', 'scenario': self.scenario.id,
            'environment': self.env.id, 'trigger_type': 'INTERVAL', 'interval_seconds': 3600,
        }
        data.update(over)
        return data

    def test_create_initialises_next_run_time(self):
        """⚠️ R11：新建的 ACTIVE 任务 ``next_run_time`` **必须非空** —— 否则永不触发且无报错。"""
        resp = self.client.post(self.url, self.payload(), format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertIsNotNone(resp.data['next_run_time'])
        task = PerfScheduledTask.objects.get(id=resp.data['id'])
        self.assertIsNotNone(task.next_run_time)
        self.assertEqual(task.status, 'ACTIVE')

    def test_patch_recalculates_next_run_time(self):
        task = self.make_task(next_run_time=timezone.now() + timedelta(seconds=60))
        before = task.next_run_time
        resp = self.client.patch(f'{self.url}{task.id}/',
                                 {'interval_seconds': 7200}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertGreater(task.next_run_time, before)

    def test_pause_clears_and_activate_restores(self):
        task = self.make_task(next_run_time=timezone.now() + timedelta(seconds=60))

        resp = self.client.post(f'{self.url}{task.id}/pause/')
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertEqual(task.status, 'PAUSED')
        self.assertIsNone(task.next_run_time)

        resp = self.client.post(f'{self.url}{task.id}/activate/')
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertEqual(task.status, 'ACTIVE')
        self.assertIsNotNone(task.next_run_time)

    def test_activate_with_unparseable_rule_is_rejected(self):
        """激活却算不出下次时间 → 明确 400，而不是"激活着但永远不跑"。"""
        task = self.make_task(trigger_type='CRON', cron_expression='0 3 * * *',
                              next_run_time=None, status='PAUSED')
        task.cron_expression = '坏表达式'
        task.save(update_fields=['cron_expression'])
        resp = self.client.post(f'{self.url}{task.id}/activate/')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('执行时间', str(resp.data))

    def test_scenario_of_other_project_rejected(self):
        other = Project.objects.create(name='别的项目', owner=self.owner)
        other_scenario = PerfScenario.objects.create(
            project=other, name='别人的场景', mode='script', created_by=self.owner)
        resp = self.client.post(self.url, self.payload(scenario=other_scenario.id), format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不属于该项目', str(resp.data))

    def test_form_mode_requires_environment(self):
        data = self.payload()
        data.pop('environment')
        resp = self.client.post(self.url, data, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('环境', str(resp.data))

    def test_cron_requires_expression(self):
        resp = self.client.post(self.url, self.payload(trigger_type='CRON', cron_expression=''),
                                format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Cron', str(resp.data))

    def test_interval_requires_positive_seconds(self):
        resp = self.client.post(self.url, self.payload(interval_seconds=0), format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('间隔秒数', str(resp.data))

    def test_once_requires_future_time(self):
        resp = self.client.post(self.url, self.payload(
            trigger_type='ONCE', execute_at=timezone.now() - timedelta(minutes=1)), format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('晚于当前时间', str(resp.data))

    def test_run_now_launches_and_updates_counters(self):
        """立即执行一次：走定时任务的自己那条路径，计数必须同步（否则页面像坏了）。"""
        task = self.make_task()
        with _patch_dispatch() as dispatch:
            resp = self.client.post(f'{self.url}{task.id}/run_now/')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(dispatch.called)
        run = PerfTestRun.objects.get(id=resp.data['id'])
        self.assertEqual(run.trigger_type, 'manual')   # 人点的，不是 scheduled
        task.refresh_from_db()
        self.assertEqual(task.total_runs, 1)
        self.assertEqual(task.successful_runs, 1)
        self.assertEqual(task.skipped_runs, 0)
        self.assertIsNotNone(task.last_run_time)
        self.assertEqual(task.last_result['run_id'], run.id)

    def test_run_now_blocked_records_skip_not_failure(self):
        task = self.make_task()
        PerfTestRun.objects.create(scenario=self.scenario, project=self.project,
                                   status='running', config={})
        with _patch_dispatch() as dispatch:
            resp = self.client.post(f'{self.url}{task.id}/run_now/')
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(dispatch.called)
        self.assertEqual(PerfTestRun.objects.count(), 1)   # 只多了那条手工的 running
        task.refresh_from_db()
        self.assertEqual(task.skipped_runs, 1)
        self.assertEqual(task.failed_runs, 0)
        self.assertEqual(task.total_runs, task.successful_runs + task.failed_runs + task.skipped_runs)

    def test_outsider_cannot_see_others_task(self):
        task = self.make_task()
        outsider = User.objects.create_user(username='perf_sched_outsider', password='x')
        self.client.force_authenticate(user=outsider)
        resp = self.client.get(f'{self.url}{task.id}/')
        self.assertEqual(resp.status_code, 404)


class LaunchPerfRunTests(_ScheduledTaskFixture):
    """唯一执行入口（§7-5）。"""

    def test_defaults_fall_back_to_scenario(self):
        with _patch_dispatch():
            run = launch_perf_run(scenario=self.scenario, environment=self.env,
                                 trigger_type=PerfTestRun.TRIGGER_SCHEDULED,
                                 created_by=self.owner)
        self.assertEqual(run.config['users'], 10)
        self.assertEqual(run.config['spawn_rate'], 2)
        self.assertEqual(run.config['run_time'], '1m')

    def test_blank_params_fall_back_not_zero(self):
        """⚠️ "留空"必须回落场景默认，不能被当成 0 并发。"""
        with _patch_dispatch():
            run = launch_perf_run(scenario=self.scenario, environment=self.env,
                                 users='', spawn_rate=None, run_time='')
        self.assertEqual(run.config['users'], 10)
        self.assertEqual(run.config['spawn_rate'], 2)
        self.assertEqual(run.config['run_time'], '1m')

    def test_form_mode_without_environment_raises(self):
        with self.assertRaises(PerfLaunchError) as ctx:
            launch_perf_run(scenario=self.scenario, environment=None)
        self.assertIn('环境', str(ctx.exception))

    def test_environment_of_other_project_raises(self):
        other = Project.objects.create(name='别的项目', owner=self.owner)
        other_env = ProjectEnvironment.objects.create(
            project=other, name='x', base_url='http://other')
        with self.assertRaises(PerfLaunchError):
            launch_perf_run(scenario=self.scenario, environment=other_env)

    def test_r10_blocks_when_running(self):
        PerfTestRun.objects.create(scenario=self.scenario, project=self.project,
                                   status='running', config={})
        with self.assertRaises(PerfLaunchError) as ctx:
            launch_perf_run(scenario=self.scenario, environment=self.env)
        self.assertIn('已有压测在执行中', str(ctx.exception))

    def test_trigger_type_is_passed_through(self):
        for trigger in (PerfTestRun.TRIGGER_MANUAL, PerfTestRun.TRIGGER_API):
            with _patch_dispatch():
                run = launch_perf_run(scenario=self.scenario, environment=self.env,
                                      trigger_type=trigger)
            self.assertEqual(run.trigger_type, trigger)


class SchedulePerfTasksTests(_ScheduledTaskFixture):
    """调度主循环里的那一行（§7-4 / §7-11）。"""

    def _due(self, **kwargs):
        kwargs.setdefault('next_run_time', timezone.now() - timedelta(seconds=5))
        return self.make_task(**kwargs)

    def test_due_task_launches_scheduled_run(self):
        task = self._due()
        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()
        self.assertEqual(count, 1)
        self.assertTrue(dispatch.called)

        run = PerfTestRun.objects.get()
        self.assertEqual(run.trigger_type, 'scheduled')   # TRIGGER_SCHEDULED 的唯一写入点
        self.assertEqual(run.status, 'pending')

        task.refresh_from_db()
        self.assertEqual(task.total_runs, 1)
        self.assertEqual(task.successful_runs, 1)
        self.assertEqual(task.skipped_runs, 0)
        self.assertEqual(task.last_result['run_id'], run.id)
        self.assertIsNotNone(task.last_run_time)
        # next_run_time 必须**先推进**，否则 60s 粒度会重复触发（R3）
        self.assertGreater(task.next_run_time, timezone.now())

    def test_not_due_task_is_ignored(self):
        self._due(next_run_time=timezone.now() + timedelta(hours=1))
        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()
        self.assertEqual(count, 0)
        self.assertFalse(dispatch.called)
        self.assertEqual(PerfTestRun.objects.count(), 0)

    def test_concurrency_occupied_records_skip_not_failure(self):
        """R10 占用 → 跳过（不建 run、不算失败），否则夜跑会变成一条假失败记录。"""
        PerfTestRun.objects.create(scenario=self.scenario, project=self.project,
                                   status='running', config={})
        task = self._due()
        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()
        self.assertEqual(count, 0)
        self.assertFalse(dispatch.called)
        self.assertEqual(PerfTestRun.objects.count(), 1)

        task.refresh_from_db()
        self.assertEqual(task.skipped_runs, 1)
        self.assertEqual(task.failed_runs, 0)
        self.assertEqual(task.last_result['status'], 'skipped')
        self.assertIn('执行中', task.last_result['reason'])

    def test_dead_interface_records_skip(self):
        request_id = self.api_request.id
        self.api_request.delete()
        task = self._due()
        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()
        self.assertEqual(count, 0)
        self.assertFalse(dispatch.called)
        task.refresh_from_db()
        self.assertEqual(task.skipped_runs, 1)
        self.assertIn('不可用', task.last_result['reason'])
        self.assertIn(str(request_id), task.last_result['reason'])

    def test_counter_invariant_holds(self):
        PerfTestRun.objects.create(scenario=self.scenario, project=self.project,
                                   status='running', config={})
        blocked = self._due(name='被占用的')
        with _patch_dispatch():
            self.run_perf_scheduler()

        blocked.refresh_from_db()
        self.assertEqual(
            blocked.total_runs,
            blocked.successful_runs + blocked.failed_runs + blocked.skipped_runs,
        )

    def test_once_task_is_completed_after_run(self):
        """单次任务跑完即收尾 —— 否则长期挂 ACTIVE 且 next_run_time=None，语义含糊（R14）。"""
        task = self.make_task(
            trigger_type='ONCE', interval_seconds=None,
            execute_at=timezone.now() - timedelta(seconds=1),
            next_run_time=timezone.now() - timedelta(seconds=1))
        with _patch_dispatch():
            self.run_perf_scheduler()
        task.refresh_from_db()
        self.assertEqual(task.status, 'COMPLETED')
        self.assertIsNone(task.next_run_time)
        self.assertEqual(PerfTestRun.objects.count(), 1)

    def test_same_tick_same_project_only_one_run(self):
        """⚠️ R16：R10 只查 running，刚建的 run 还是 pending → 必须靠调度器内部去重。"""
        first = self._due(name='A')
        second = self._due(name='B')
        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()

        self.assertEqual(count, 1)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(PerfTestRun.objects.count(), 1)

        first.refresh_from_db()
        second.refresh_from_db()
        skipped = first if first.skipped_runs else second
        launched = second if first.skipped_runs else first
        self.assertEqual(skipped.skipped_runs, 1)
        self.assertIn('已发起过', skipped.last_result['reason'])
        self.assertEqual(launched.successful_runs, 1)

    def test_different_projects_both_launch_in_same_tick(self):
        """去重按项目粒度 —— 不同项目互不影响。"""
        other = Project.objects.create(name='另一个项目', owner=self.owner)
        other_env = ProjectEnvironment.objects.create(
            project=other, name='环境', base_url='http://other')
        other_scenario = PerfScenario.objects.create(
            project=other, name='场景', mode='script',
            locustfile='from locust import HttpUser\n', created_by=self.owner)

        self._due(name='本项目的')
        self.make_task(name='别人项目的', project=other, scenario=other_scenario,
                       environment=other_env, next_run_time=timezone.now() - timedelta(seconds=5))

        with _patch_dispatch() as dispatch:
            count = self.run_perf_scheduler()
        self.assertEqual(count, 2)
        self.assertEqual(PerfTestRun.objects.count(), 2)


class PerfExecutionEntryPointSourceTests(SimpleTestCase):
    """把「唯一执行入口」钉死在源码级（PITFALLS #3：同一语义别写两遍）。"""

    @property
    def _dir(self):
        return Path(__file__).resolve().parent

    def _source(self, name):
        return (self._dir / name).read_text(encoding='utf-8')

    def _method_body(self, src, name, indent='    '):
        """切片出某个方法体（**不能对整个文件断言** —— 别的方法合法使用同一符号）。"""
        marker = f'{indent}def {name}('
        start = src.index(marker)
        end = src.find(f'\n{indent}def ', start + len(marker))
        return src[start:end if end != -1 else len(src)]

    def test_run_creation_lives_only_in_runner(self):
        self.assertNotIn('PerfTestRun.objects.create(', self._source('views.py'))
        self.assertIn('PerfTestRun.objects.create(', self._source('runner.py'))

    def test_execute_delegates_to_launch_perf_run(self):
        views = self._source('views.py')
        body = self._method_body(views, 'execute')
        # 执行语义（含现读接口）不得留在视图里
        self.assertNotIn('rebuild_form_config(', body)
        # 正向：确实委派出去了，而不是自己又写了一遍
        self.assertIn('launch_perf_run(', body)
        self.assertIn('trigger_type=PerfTestRun.TRIGGER_MANUAL', body)

    def test_scheduler_uses_shared_launch_entry(self):
        src = (self._dir.parent / 'core' / 'management' / 'commands'
               / 'run_all_scheduled_tasks.py').read_text(encoding='utf-8')
        body = self._method_body(src, 'schedule_perf_tasks')
        self.assertIn('launch_perf_run(', body)
        # 调度器同样不允许自己建 run
        self.assertNotIn('PerfTestRun.objects.create(', body)
        # R16：同 tick 同项目去重要在
        self.assertIn('launched_projects', body)


# --------------------------------------------------------------------------- #
# P4-b 基线对比（纯计算）
# --------------------------------------------------------------------------- #

def _summary(**over):
    """一份「正常成功执行」的 stats_summary（键名照 services.parse_stats_csv）。"""
    data = {
        'total_requests': 1000,
        'total_failures': 0,
        'fail_ratio': 0.0,
        'rps': 100.0,
        'avg_ms': 20.0,
        'p50': 15.0,
        'p95': 30.0,
        'p99': 50.0,
        'max_ms': 80.0,
    }
    data.update(over)
    return data


class BaselineCompareTests(TestCase):
    """``compare_runs`` 的边界：方向 / 越阈 / N/A / 除零 / 缺汇总 / 跨环境。"""

    def _run(self, status='success', summary=None, env_id=None, scenario_id=1, **over):
        """**未落库**的 run（compare 只读属性，不需要 DB）。"""
        return PerfTestRun(
            id=over.pop('pk', 1), status=status, scenario_id=scenario_id,
            environment_id=env_id, stats_summary=summary if summary is not None else _summary(),
            config={'users': 10}, **over,
        )

    def _metric(self, result, key):
        return next(m for m in result['metrics'] if m['key'] == key)

    def test_regressed_when_latency_up(self):
        result = compare_runs(
            self._run(pk=1, summary=_summary(p95=100.0)),
            self._run(pk=2, summary=_summary(p95=200.0)),
        )
        m = self._metric(result, 'p95')
        self.assertEqual(m['direction'], 'worse')
        self.assertEqual(m['delta'], 100.0)
        self.assertEqual(m['delta_pct'], 1.0)
        self.assertEqual(result['verdict'], 'regressed')
        self.assertTrue(result['comparable'])

    def test_improved_when_rps_up(self):
        """吞吐变大 = 变好（方向语义与延迟相反，必须集中在一处）。"""
        result = compare_runs(
            self._run(pk=1, summary=_summary(rps=100.0)),
            self._run(pk=2, summary=_summary(rps=150.0)),
        )
        m = self._metric(result, 'rps')
        self.assertEqual(m['direction'], 'better')
        self.assertEqual(result['verdict'], 'improved')

    def test_unchanged_when_identical(self):
        result = compare_runs(self._run(pk=1), self._run(pk=2))
        self.assertEqual(result['verdict'], 'unchanged')
        self.assertTrue(all(m['direction'] == 'same' for m in result['metrics']))

    def test_breached_by_absolute_threshold(self):
        result = compare_runs(
            self._run(pk=1, summary=_summary(p95=100.0)),
            self._run(pk=2, summary=_summary(p95=200.0)),
            {'p95_ms': 150},
        )
        m = self._metric(result, 'p95')
        self.assertEqual(m['threshold'], 150)
        self.assertTrue(m['breached'])

    def test_rps_min_threshold_flags_low_throughput(self):
        result = compare_runs(
            self._run(pk=1, summary=_summary(rps=200.0)),
            self._run(pk=2, summary=_summary(rps=90.0)),
            {'rps_min': 100},
        )
        m = self._metric(result, 'rps')
        self.assertTrue(m['breached'])  # 90 < 100 下限
        self.assertEqual(m['direction'], 'worse')

    def test_breached_by_regression_pct_latency(self):
        result = compare_runs(
            self._run(pk=1, summary=_summary(p95=100.0)),
            self._run(pk=2, summary=_summary(p95=115.0)),  # 恶化 15%
            {'regression_pct': 0.1},
        )
        self.assertTrue(self._metric(result, 'p95')['breached'])

    def test_rps_regression_pct_treats_lower_as_worse(self):
        """⚠️ 吞吐变小才是恶化 —— delta_pct 是负数，不能被误判成"没越阈"。"""
        result = compare_runs(
            self._run(pk=1, summary=_summary(rps=100.0)),
            self._run(pk=2, summary=_summary(rps=80.0)),  # 恶化 20%
            {'regression_pct': 0.1},
        )
        m = self._metric(result, 'rps')
        self.assertEqual(m['direction'], 'worse')
        self.assertEqual(m['delta_pct'], -0.2)
        self.assertTrue(m['breached'])

    def test_na_metric_excluded_from_verdict(self):
        """目标端 P95 缺失 → 该指标 n/a，不参与 verdict，也不报错。"""
        result = compare_runs(
            self._run(pk=1),
            self._run(pk=2, summary=_summary(p95=None)),
        )
        m = self._metric(result, 'p95')
        self.assertEqual(m['direction'], 'n/a')
        self.assertIsNone(m['delta'])
        self.assertEqual(result['verdict'], 'unchanged')

    def test_zero_baseline_yields_null_delta_pct(self):
        """除零：基线值为 0 → delta_pct 为 None，绝不产出 inf/NaN。"""
        result = compare_runs(
            self._run(pk=1, summary=_summary(rps=0.0)),
            self._run(pk=2, summary=_summary(rps=50.0)),
        )
        m = self._metric(result, 'rps')
        self.assertIsNone(m['delta_pct'])
        self.assertEqual(m['delta'], 50.0)

    def test_missing_summary_is_incomparable_not_error(self):
        result = compare_runs(
            self._run(pk=1, summary={}),
            self._run(pk=2, status='failed', summary={}),
        )
        self.assertFalse(result['comparable'])
        self.assertEqual(result['verdict'], 'incomparable')
        self.assertTrue(result['warnings'])

    def test_environment_mismatch_warns_but_does_not_block(self):
        # run_brief 会读 environment.name → 需要真实环境记录（只为拿名字）
        owner = User.objects.create_user(username='perf_cmp_env', password='x')
        project = Project.objects.create(name='对比项目', owner=owner)
        env_a = ProjectEnvironment.objects.create(
            project=project, name='预发', base_url='http://a.com')
        env_b = ProjectEnvironment.objects.create(
            project=project, name='生产', base_url='http://b.com')
        result = compare_runs(
            self._run(pk=1, env_id=env_a.id),
            self._run(pk=2, env_id=env_b.id),
        )
        self.assertTrue(result['comparable'])
        self.assertTrue(any('环境' in w for w in result['warnings']))

    def test_total_requests_is_informational_only(self):
        """总请求数变化**不**影响 verdict（受时长/提前结束影响，算进去会误导）。"""
        result = compare_runs(
            self._run(pk=1, summary=_summary(total_requests=1000)),
            self._run(pk=2, summary=_summary(total_requests=10)),
        )
        self.assertTrue(self._metric(result, 'total_requests')['informational'])
        self.assertEqual(result['verdict'], 'unchanged')

    def test_build_trend_shape(self):
        runs = [
            self._run(pk=7, summary=_summary(p95=42.0)),
        ]
        points = build_trend(runs)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]['run_id'], 7)
        self.assertEqual(points[0]['p95'], 42.0)


class _BaselineFixture(APITestCase):
    """共享夹具：owner 项目（含环境 + 成功执行）与 stranger 项目（用于越权断言）。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='perf_base_owner', password='x')
        self.stranger = User.objects.create_user(username='perf_base_stranger', password='x')

        self.project = Project.objects.create(name='基线项目', owner=self.owner)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='预发', base_url='http://example.com')
        self.scenario = PerfScenario.objects.create(
            project=self.project, name='场景A', mode='script',
            locustfile='from locust import HttpUser\n', created_by=self.owner)

        self.other_project = Project.objects.create(name='他人项目', owner=self.stranger)
        self.other_scenario = PerfScenario.objects.create(
            project=self.other_project, name='他人场景', mode='script',
            locustfile='from locust import HttpUser\n', created_by=self.stranger)

    def make_run(self, scenario=None, status='success', summary=None, finished_at=None, **over):
        scenario = scenario or self.scenario
        # 环境只在同项目内挂（跨项目夹具不该出现"别的项目的环境"这种脏数据）
        env = self.env if scenario.project_id == self.project.id else None
        return PerfTestRun.objects.create(
            scenario=scenario, project=scenario.project, environment=env,
            config={'users': 10}, status=status,
            stats_summary=_summary() if summary is None else summary,
            finished_at=finished_at,
            **over,
        )

    def make_baseline(self, run=None, **over):
        data = {
            'project': self.project, 'scenario': self.scenario,
            'name': 'P95 基线', 'baseline_run': run or self.make_run(),
            'threshold_rules': {'p95_ms': 500}, 'created_by': self.owner,
        }
        data.update(over)
        return PerfBaseline.objects.create(**data)


class PerfBaselineApiTests(_BaselineFixture):
    """基线创建的**服务端权威**校验（§7-10）+ 对比接口 + 越权（R12）。"""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=self.owner)
        self.url = '/api/perf-testing/baselines/'

    def payload(self, **over):
        run = self.make_run()
        data = {
            'project': self.project.id, 'scenario': self.scenario.id,
            'name': 'P95 基线', 'baseline_run': run.id,
            'threshold_rules': {'p95_ms': 500},
        }
        data.update(over)
        return data

    def test_create_baseline_ok(self):
        resp = self.client.post(self.url, self.payload(), format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['scenario_name'], '场景A')
        self.assertEqual(resp.data['baseline_run_summary']['p95'], 30.0)

    def test_baseline_run_of_other_scenario_rejected(self):
        other_run = self.make_run(scenario=self.other_scenario)
        resp = self.client.post(
            self.url, self.payload(baseline_run=other_run.id), format='json')
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('baseline_run', resp.data)

    def test_failed_run_rejected(self):
        failed = self.make_run(status='failed')
        resp = self.client.post(self.url, self.payload(baseline_run=failed.id), format='json')
        self.assertEqual(resp.status_code, 400, resp.data)

    def test_empty_summary_rejected(self):
        empty = self.make_run(summary={})
        resp = self.client.post(self.url, self.payload(baseline_run=empty.id), format='json')
        self.assertEqual(resp.status_code, 400, resp.data)

    def test_compare_happy_path(self):
        baseline = self.make_baseline(run=self.make_run(summary=_summary(p95=100.0)))
        target = self.make_run(summary=_summary(p95=200.0))
        resp = self.client.post(
            f'{self.url}{baseline.id}/compare/', {'run_id': target.id}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['verdict'], 'regressed')
        self.assertEqual(resp.data['baseline_run']['id'], baseline.baseline_run_id)

    def test_compare_missing_run_id_is_400(self):
        baseline = self.make_baseline()
        resp = self.client.post(f'{self.url}{baseline.id}/compare/', {}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_compare_with_invisible_run_is_404(self):
        """🔒 R12：知道他人项目的 run id 也不能读到数据（越权/IDOR）。"""
        baseline = self.make_baseline()
        foreign = self.make_run(scenario=self.other_scenario)
        resp = self.client.post(
            f'{self.url}{baseline.id}/compare/', {'run_id': foreign.id}, format='json')
        self.assertEqual(resp.status_code, 404, resp.data)

    def test_stranger_cannot_see_baseline(self):
        baseline = self.make_baseline()
        self.client.force_authenticate(user=self.stranger)
        resp = self.client.get(f'{self.url}{baseline.id}/')
        self.assertEqual(resp.status_code, 404)
        listing = self.client.get(self.url)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.data['count'], 0)


class ScenarioTrendTests(_BaselineFixture):
    """趋势接口：只取成功执行 / 时间升序 / limit 生效与钳位（§7-8）。"""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=self.owner)
        self.url = f'/api/perf-testing/scenarios/{self.scenario.id}/trend/'

        base = timezone.now() - timedelta(hours=10)
        self.runs = [
            self.make_run(summary=_summary(p95=10.0 + i), finished_at=base + timedelta(hours=i))
            for i in range(3)
        ]
        # 一条失败执行（必须被排除）
        self.make_run(status='failed', summary=_summary(p95=999.0),
                      finished_at=base + timedelta(hours=5))
        # 另一个场景的成功执行（必须被排除）
        self.make_run(scenario=self.other_scenario, summary=_summary(p95=888.0),
                      finished_at=base + timedelta(hours=6))
        # 「空汇总」的成功执行（必须被排除）：status=success 不代表采到了数据，
        # 它进趋势只会变成一个全空点（P95/RPS 全 null），还白占 limit 名额
        self.empty_run = self.make_run(summary={}, finished_at=base + timedelta(hours=7))

    def test_only_success_and_ascending(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200, resp.data)
        points = resp.data['points']
        self.assertEqual(resp.data['count'], 3)
        self.assertEqual([p['run_id'] for p in points], [r.id for r in self.runs])
        self.assertEqual([p['p95'] for p in points], [10.0, 11.0, 12.0])
        # 空汇总的执行不能混进来（它比 self.runs 都新，若未过滤会出现在末尾）
        self.assertNotIn(self.empty_run.id, [p['run_id'] for p in points])
        self.assertNotIn(None, [p['p95'] for p in points])

    def test_limit_is_clamped_to_at_least_one(self):
        resp = self.client.get(self.url, {'limit': 0})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 1)
        # 取最近 1 条 → 升序序列里就是最后那条
        self.assertEqual(resp.data['points'][0]['run_id'], self.runs[-1].id)

    def test_limit_takes_most_recent(self):
        resp = self.client.get(self.url, {'limit': 2})
        self.assertEqual(resp.data['count'], 2)
        self.assertEqual([p['run_id'] for p in resp.data['points']],
                         [self.runs[1].id, self.runs[2].id])

    def test_stranger_gets_404_on_scenario(self):
        self.client.force_authenticate(user=self.stranger)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 404)
