# -*- coding: utf-8 -*-
"""性能测试执行引擎（Locust）。

职责（方案 §5.2）：
1. 生成 locustfile（script 模式直写用户源码 / form 模式按配置生成 HttpUser）
2. 拼 locust headless 命令（--csv + --html，实时数据走官方 stats_history.csv，不注入 hook）
3. 用 ``apps.core.long_task.LongRunningTaskRunner`` 拉起进程
4. 后台线程 tail ``stats_history.csv`` 解析 Aggregated 行 → 落库 PerfMetricSample + 推 WS
5. 进程退出后解析 ``stats.csv`` 写 stats_summary

关键坑（方案 §5.2 实测）：
- 百分位字段无数据时是字符串 ``"N/A"``，必须 ``safe_float`` 转 None，直接 float 会崩；
- ``fail_ratio`` 在 CSV 里不存在，须自己算（累计口径，除零保护）；
- 实时曲线只取 ``Name == "Aggregated"`` 行，接口级明细结束时从 stats.csv 读一次。
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from django.db import connection

from apps.core import long_task as lt
from apps.core.ws_protocol import push_sample, push_task_event

logger = logging.getLogger(__name__)

#: WS group 前缀（方案 §4.2：perf_run_<id>）
MODULE = 'perf'

#: locust 命令额外 spawn 缓冲（ramp 完成 + 报告落盘余量），加到硬性超时里
RUNNER_TIMEOUT_BUFFER = 120.0


# --------------------------------------------------------------------------- #
# 数值解析
# --------------------------------------------------------------------------- #

def safe_float(value: Any) -> Optional[float]:
    """CSV 里无数据的百分位是字符串 ``"N/A"``，直接 float 会崩。安全转 float。"""
    if value is None:
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s or s.upper() == 'N/A':
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_duration(seconds_value) -> float:
    """把 locust 的 ``-t`` 时长字符串（如 ``30s``/``1m``/``5m``）解析为秒。"""
    if isinstance(seconds_value, (int, float)):
        return float(seconds_value)
    s = str(seconds_value).strip().lower()
    if not s:
        return 0.0
    try:
        return float(s)  # 纯数字按秒
    except ValueError:
        pass
    unit = s[-1]
    try:
        num = float(s[:-1])
    except ValueError:
        return 0.0
    return {'s': num, 'm': num * 60, 'h': num * 3600}.get(unit, num)


# --------------------------------------------------------------------------- #
# locustfile 生成
# --------------------------------------------------------------------------- #

#: ``{{var}}`` 占位（与 api_testing 的变量语法一致；``${func()}`` 走 VariableResolver）
_VAR_PATTERN = re.compile(r'\{\{\s*([^{}]+?)\s*\}\}')


def _assertion_helper_source() -> str:
    """把 api_testing 的 ``execute_assertions`` 源码搬进 locustfile。

    **为什么搬源码而不是重写**：断言判定如果各写一套，两处迟早判得不一样
    （"同一语义写两遍必然改一处漏一处"）。这里直接 ``inspect.getsource`` 复制同一个函数，
    保证压测侧的判定口径与接口调试/自动化完全一致。

    locust 子进程只跑 ``requests``，不跑 Django，所以不能在 locustfile 里 import
    ``api_testing.utils``（它 import 了 models）；复制源码是唯一既复用又解耦的做法。
    """
    from apps.api_testing.utils import execute_assertions

    import inspect
    return inspect.getsource(execute_assertions).rstrip()


def _assertion_runner_source() -> str:
    """locust 侧的断言包装：把断言结果映射成虚拟用户的成功/失败。"""
    return (
        'def _check_assertions(resp, assertions):\n'
        '    """按 api_testing 的判定结果标记成功/失败（resp 是 requests.Response）。"""\n'
        '    for item in assertions:\n'
        "        if item.get('type') == 'response_time':\n"
        "            item['actual_time'] = resp.elapsed.total_seconds() * 1000\n"
        '    for result in execute_assertions(resp, assertions):\n'
        "        if not result.get('passed'):\n"
        "            label = result.get('name') or result.get('type')\n"
        "            detail = result.get('error') or '期望 %s，实际 %s' % (\n"
        "                result.get('expected'), result.get('actual'))\n"
        "            resp.failure('断言失败 [%s] %s' % (label, detail))\n"
        '            return\n'
        '    resp.success()\n'
    )


def _resolve_text(value: Any, context, unresolved: set) -> Any:
    """解析字符串里的 ``{{var}}`` 与 ``${func()}``；未解析到的变量名记进 ``unresolved``。"""
    if not isinstance(value, str):
        return value

    from apps.core.variable_resolver import VariableResolver

    def _replace(match):
        name = match.group(1)
        resolved = context.resolve_reference(name)
        if resolved is None:
            unresolved.add(name)
            return match.group(0)
        if isinstance(resolved, (dict, list)):
            return json.dumps(resolved, ensure_ascii=False)
        return str(resolved)

    return VariableResolver().resolve(_VAR_PATTERN.sub(_replace, value))


def _resolve_mapping(mapping: Dict[str, Any], context, unresolved: set) -> Dict[str, Any]:
    resolved: Dict[str, Any] = {}
    for key, value in (mapping or {}).items():
        resolved[str(key)] = _resolve_text(value, context, unresolved)
    return resolved


def _task_request_kwargs(task: Dict[str, Any], context, unresolved: set) -> Dict[str, Any]:
    """把任务快照翻译成 locust/requests 的请求参数。"""
    kwargs: Dict[str, Any] = {}

    headers = _resolve_mapping(task.get('headers') or {}, context, unresolved)
    params = _resolve_mapping(task.get('query') or {}, context, unresolved)

    auth = task.get('auth') or {}
    atype = str(auth.get('type') or '')
    if atype == 'bearer':
        headers['Authorization'] = 'Bearer ' + str(_resolve_text(auth.get('token') or '', context, unresolved))
    elif atype == 'basic':
        kwargs['auth'] = (
            str(_resolve_text(auth.get('username') or '', context, unresolved)),
            str(_resolve_text(auth.get('password') or '', context, unresolved)),
        )
    elif atype == 'apikey':
        key = str(_resolve_text(auth.get('key') or '', context, unresolved))
        val = _resolve_text(auth.get('value') or '', context, unresolved)
        if str(auth.get('in') or 'header').lower() == 'query':
            params[key] = val
        else:
            headers[key] = val

    if headers:
        kwargs['headers'] = headers
    if params:
        kwargs['params'] = params

    body = task.get('body')
    if isinstance(body, dict) and 'kind' not in body:
        # 兼容快照改造前的旧结构（body 直接就是请求体，旧生成器按 JSON 处理）——
        # 存量场景重跑时行为不变，不会因为升级静默丢掉请求体。
        body = {'kind': 'json', 'data': body} if body else {'kind': 'none'}
    body = body or {}
    kind = str(body.get('kind') or 'none')
    data = body.get('data')
    if kind == 'json':
        kwargs['json'] = _resolve_json_body(data, context, unresolved)
    elif kind == 'form':
        kwargs['data'] = _resolve_json_body(data, context, unresolved)
    elif kind == 'raw':
        kwargs['data'] = _resolve_text(data if isinstance(data, str) else str(data), context, unresolved)

    return kwargs


def _resolve_json_body(data: Any, context, unresolved: set) -> Any:
    """递归解析请求体里的占位符（dict/list/标量都要走到）。"""
    if isinstance(data, dict):
        return {k: _resolve_json_body(v, context, unresolved) for k, v in data.items()}
    if isinstance(data, list):
        return [_resolve_json_body(v, context, unresolved) for v in data]
    if isinstance(data, str):
        return _resolve_text(data, context, unresolved)
    return data


def generate_form_locustfile(form_config: Dict[str, Any], *,
                             variables: Optional[Dict[str, Any]] = None,
                             project_id: Optional[int] = None) -> str:
    """根据表单配置生成一个 HttpUser locustfile。

    ``form_config.tasks`` 是**执行时**由
    :func:`apps.perf_testing.api_snapshot.rebuild_form_config` 现读接口定义算出的快照
    （场景库里只存 ``[{request_id, weight}]``，即"压测永远跟着接口走"），
    结构：``{"request_id","name","method","path","query","headers","body","auth",
    "assertions","weight"}``。

    :param variables: 解析 ``{{var}}`` 用的变量（环境变量 + base_url）；
        项目全局变量由 ``ExecutionContext`` 自行按 ``project_id`` 加载。
    :raises ValueError: 有占位符解析不出来（宁可明确失败，也不发出带着字面量
        ``{{token}}`` 的请求 —— 那样只会得到一堆 401 和一个看不懂的压测结果）。
    """
    tasks = form_config.get('tasks') or []
    if not tasks:
        raise ValueError('表单模式下 form_config.tasks 不能为空')

    from apps.api_testing.execution_engine import ExecutionContext
    from apps.core.env_shim import ProjectEnvironmentShim

    context = ExecutionContext.from_environment(
        ProjectEnvironmentShim(_VariablesCarrier(variables or {})), project_id=project_id,
    )

    unresolved: set = set()
    rendered: List[str] = []
    needs_assertions = False

    for idx, task in enumerate(tasks):
        weight = safe_int(task.get('weight', 1), 1)
        method = str(task.get('method') or 'GET').upper()
        path = _resolve_text(str(task.get('path') or '/'), context, unresolved)

        kwargs = _task_request_kwargs(task, context, unresolved)
        call_args = [json.dumps(method), json.dumps(path, ensure_ascii=False)]
        for key, value in kwargs.items():
            if key == 'auth':
                user, password = value
                call_args.append('auth=(%s, %s)' % (
                    json.dumps(user, ensure_ascii=False),
                    json.dumps(password, ensure_ascii=False),
                ))
            else:
                call_args.append('%s=%s' % (key, json.dumps(value, ensure_ascii=False)))

        assertions = task.get('assertions') or []
        if assertions:
            needs_assertions = True
            call_args.append('catch_response=True')
            assertions_literal = json.dumps(assertions, ensure_ascii=False)
            rendered.append(f'    @task({weight})')
            rendered.append(f'    def task_{idx}(self):')
            rendered.append(f'        with self.client.request({", ".join(call_args)}) as resp:')
            rendered.append(f'            _check_assertions(resp, {assertions_literal})')
        else:
            rendered.append(f'    @task({weight})')
            rendered.append(f'    def task_{idx}(self):')
            rendered.append(f'        self.client.request({", ".join(call_args)})')
        rendered.append('')

    if unresolved:
        raise ValueError(
            '以下变量无法解析：%s。可用来源是目标环境的环境变量或项目全局变量；'
            '若它们本应由前置接口的提取器在运行时产生，则当前不支持 —— '
            '压测的每个虚拟用户相互独立，没有"顺序流"语义。'
            % '、'.join(sorted('{{%s}}' % name for name in unresolved))
        )

    header: List[str] = [
        '# 由 TestHub 性能测试生成（接口来自项目接口列表，非手工录入）',
        f'# 快照时间：{form_config.get("snapshot_at") or "-"}',
        'from locust import HttpUser, task, between',
        'import json',
        '',
    ]
    if needs_assertions:
        header += ['', _assertion_helper_source(), '', _assertion_runner_source()]

    body_lines = [
        '',
        'class FormUser(HttpUser):',
        '    wait_time = between(1, 3)',
        '',
    ]
    return '\n'.join(header + body_lines + rendered) + '\n'


class _VariablesCarrier:
    """给 ``ProjectEnvironmentShim`` 用的最小载体（只有 variables，没有 base_url 字段）。"""

    def __init__(self, variables: Dict[str, Any]):
        self.variables = variables
        self.base_url = variables.get('base_url')


def write_locustfile(run_dir: Path, scenario, config: Dict[str, Any]) -> Path:
    """把 locustfile 写到 run_dir，返回其绝对路径。

    - script 模式：直接写场景的 ``locustfile`` 源码；
    - form 模式：由 ``config['form_config']`` 生成 —— 那是**执行时**从接口库现读出来的
      任务快照（场景里只存引用），所以这里拿到的永远是接口的当前定义。
    """
    if scenario is not None and scenario.mode == 'script':
        source = scenario.locustfile or ''
        if not source.strip():
            raise ValueError('脚本模式下场景 locustfile 为空')
    else:
        source = generate_form_locustfile(
            config.get('form_config') or {},
            variables=config.get('variables') or {},
            project_id=getattr(scenario, 'project_id', None) or config.get('project_id'),
        )

    path = run_dir / 'locustfile.py'
    path.write_text(source, encoding='utf-8')
    return path


# --------------------------------------------------------------------------- #
# 命令生成
# --------------------------------------------------------------------------- #

def build_locust_command(locustfile: Path, artifacts_dir: Path,
                         users: int, spawn_rate: int, run_time: str,
                         host: Optional[str] = None) -> List[str]:
    """拼 locust headless 命令。用 ``python -m locust`` 规避 venv console script
    不在子进程 PATH 的问题（与 tool_registry 三级回退同理）。"""
    csv_prefix = artifacts_dir / 'locust'
    cmd = [
        sys.executable, '-m', 'locust',
        '-f', str(locustfile),
        '--headless',
        '-u', str(int(users)),
        '-r', str(int(spawn_rate)),
        '-t', str(run_time),
        '--csv', str(csv_prefix),
        '--html', str(artifacts_dir / 'report.html'),
        '--only-summary',
    ]
    if host:
        cmd += ['--host', str(host)]
    return cmd


# --------------------------------------------------------------------------- #
# CSV 解析
# --------------------------------------------------------------------------- #

#: stats_history.csv 实测列名（方案 §5.2，照抄不凭印象）
HISTORY_COLUMNS = [
    'Timestamp', 'User Count', 'Type', 'Name', 'Requests/s', 'Failures/s',
    '50%', '66%', '75%', '80%', '90%', '95%', '98%', '99%', '99.9%', '99.99%', '100%',
    'Total Request Count', 'Total Failure Count',
    'Total Median Response Time', 'Total Average Response Time',
    'Total Min Response Time', 'Total Max Response Time', 'Total Average Content Size',
]


def parse_history_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """解析 stats_history.csv 的一行（dict）。仅 ``Name == "Aggregated"`` 返回采样，
    其余（各接口明细行）返回 None。"""
    if row.get('Name') != 'Aggregated':
        return None

    total_requests = safe_int(row.get('Total Request Count'))
    total_failures = safe_int(row.get('Total Failure Count'))
    fail_ratio = (total_failures / total_requests) if total_requests else 0.0

    ts = safe_float(row.get('Timestamp'))
    return {
        'ts': ts,
        'user_count': safe_int(row.get('User Count')),
        'rps': safe_float(row.get('Requests/s')) or 0.0,
        'fail_rps': safe_float(row.get('Failures/s')) or 0.0,
        'avg_ms': safe_float(row.get('Total Average Response Time')) or 0.0,
        'p50': safe_float(row.get('50%')),
        'p95': safe_float(row.get('95%')),
        'p99': safe_float(row.get('99%')),
        'max_ms': safe_float(row.get('Total Max Response Time')),
        'total_requests': total_requests,
        'total_failures': total_failures,
        'fail_ratio': round(fail_ratio, 6),
    }


def parse_stats_csv(path: Path) -> Dict[str, Any]:
    """解析 locust ``stats.csv``（最终快照），返回 stats_summary dict。"""
    summary: Dict[str, Any] = {
        'total_requests': 0,
        'total_failures': 0,
        'fail_ratio': 0.0,
        'rps': 0.0,
        'avg_ms': 0.0,
        'p50': None,
        'p95': None,
        'p99': None,
        'max_ms': None,
        'endpoints': [],
    }
    if not path.exists():
        return summary

    rows = list(csv.DictReader(path.read_text(encoding='utf-8', errors='replace').splitlines()))
    for row in rows:
        name = row.get('Name', '')
        requests = safe_int(row.get('Request Count'))
        failures = safe_int(row.get('Failure Count'))
        ratio = (failures / requests) if requests else 0.0
        endpoint = {
            'name': name,
            'method': row.get('Type', ''),
            'requests': requests,
            'failures': failures,
            'fail_ratio': round(ratio, 6),
            'avg_ms': safe_float(row.get('Average Response Time')) or 0.0,
            'p95': safe_float(row.get('95%')),
            'rps': safe_float(row.get('Requests/s')) or 0.0,
        }
        if name == 'Aggregated':
            summary.update({
                'total_requests': requests,
                'total_failures': failures,
                'fail_ratio': round(ratio, 6),
                'rps': safe_float(row.get('Requests/s')) or 0.0,
                'avg_ms': safe_float(row.get('Average Response Time')) or 0.0,
                'p50': safe_float(row.get('50%')),
                'p95': safe_float(row.get('95%')),
                'p99': safe_float(row.get('99%')),
                'max_ms': safe_float(row.get('Max Response Time')),
            })
        else:
            summary['endpoints'].append(endpoint)
    return summary


def parse_stats_history(path: Path) -> Iterator[Dict[str, Any]]:
    """顺序读取整个 stats_history.csv，逐行产出 Aggregated 采样（事后补采 / 单测用）。"""
    if not path.exists():
        return
    for row in csv.DictReader(path.read_text(encoding='utf-8', errors='replace').splitlines()):
        sample = parse_history_row(row)
        if sample is not None:
            yield sample


# --------------------------------------------------------------------------- #
# 采样线程：tail stats_history.csv
# --------------------------------------------------------------------------- #

class CsvStatsHistorySampler(threading.Thread):
    """后台线程 tail locust ``stats_history.csv``，边跑边解析 Aggregated 行。

    每轮解析出的采样经 ``on_sample`` 回调交给调用方（落库 + 推 WS）。线程自身
    不 import 业务模型，只做「读文件 + 解析」，保证可单测、且不耦合 DB。
    """

    def __init__(self, csv_path: Path, on_sample, poll_interval: float = 1.0):
        super().__init__(daemon=True, name='perf-csv-sampler')
        self.csv_path = Path(csv_path)
        self.on_sample = on_sample
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._offset = 0
        self._header: Optional[List[str]] = None
        self.error: Optional[str] = None

    def stop(self) -> None:
        self._stop_event.set()

    def _read_new(self) -> List[Dict[str, Any]]:
        """读取自上次 offset 以来的完整行，解析成 dict 列表（含 header 处理）。"""
        if not self.csv_path.exists():
            return []
        try:
            size = self.csv_path.stat().st_size
        except OSError:
            return []
        if size < self._offset:
            self._offset = 0  # 文件被重建
        if size == self._offset:
            return []

        rows: List[Dict[str, Any]] = []
        with open(self.csv_path, 'r', encoding='utf-8', errors='replace') as fp:
            fp.seek(self._offset)
            reader = csv.reader(fp)
            for raw in reader:
                if not raw:
                    continue
                if self._header is None:
                    self._header = raw
                    continue
                rows.append(dict(zip(self._header, raw)))
            self._offset = fp.tell()
        return rows

    def run(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    for row in self._read_new():
                        self.on_sample(row)
                except Exception as exc:  # noqa: BLE001
                    self.error = str(exc)
                    logger.warning('采样线程异常（忽略，继续）: %s', exc)
                time.sleep(self.poll_interval)
        finally:
            # 收尾再读一次，吃掉进程退出瞬间写入的最后一行
            try:
                for row in self._read_new():
                    self.on_sample(row)
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# 编排：拉起 → 采样 → 汇总
# --------------------------------------------------------------------------- #

def final_status(runner) -> str:
    """把 runner 的归一化状态映射为 PerfTestRun.status。

    locust 退出码语义（实测）：0 = 无失败请求；1 = 有失败请求但压测**正常完成**；
    2+ / 启动失败 / 被杀 = 压测未完成。前者应算 ``success``（失败程度由
    stats_summary.fail_ratio 表达），否则「目标偶发失败」会被误判成任务失败。
    """
    s = runner.status
    if s == lt.STATUS_SUCCESS:
        return lt.STATUS_SUCCESS
    if s == lt.STATUS_CANCELLED:
        return lt.STATUS_CANCELLED
    # s == failed：区分「压测完成但有失败请求」与「压测未完成」
    if runner.returncode == 1:
        return lt.STATUS_SUCCESS
    return lt.STATUS_FAILED


def run_perf_test(run) -> Dict[str, Any]:
    """执行一次压测（阻塞），返回结果 dict：``status`` / ``stats_summary`` / ``artifacts``。

    由 Celery task 在 longrun 队列调用。``run`` 为 PerfTestRun 实例，
    其 config 已含 users/spawn_rate/run_time/host 快照。
    """
    from .models import PerfMetricSample

    config = run.config or {}
    scenario = run.scenario

    users = safe_int(config.get('users', 10), 10)
    spawn_rate = max(1, safe_int(config.get('spawn_rate', 1), 1))
    run_time = str(config.get('run_time', '1m'))
    host = config.get('host') or (run.environment.base_url if run.environment else '')

    run_dir = lt.ensure_run_dir(MODULE, run.id)
    artifacts_dir = run_dir / lt.ARTIFACTS_DIRNAME
    locustfile = write_locustfile(run_dir, scenario, config)
    cmd = build_locust_command(locustfile, artifacts_dir, users, spawn_rate, run_time, host)

    stats_history_path = artifacts_dir / 'locust_stats_history.csv'

    # 硬性超时 = ramp 时长 + run_time + 缓冲（locust --only-summary 期间 stdout 无输出，
    # 不能用 idle_timeout，否则会被误判僵死）
    ramp = (users / spawn_rate) if spawn_rate else 0
    timeout = ramp + parse_duration(run_time) + RUNNER_TIMEOUT_BUFFER

    def _on_event(event: Dict[str, Any]) -> None:
        push_task_event(MODULE, run.id, event)

    runner = lt.LongRunningTaskRunner(
        cmd, run_dir,
        on_event=_on_event,
        timeout=timeout,
    )

    # 采样回调：解析 Aggregated 行 → 落库 + 推 WS
    first_ts_holder = {'value': None}
    last_elapsed_holder = {'value': 0}

    def _on_sample(row: Dict[str, Any]) -> None:
        sample = parse_history_row(row)
        if sample is None:
            return
        ts_val = sample.pop('ts', None)
        if ts_val is None:
            return
        if first_ts_holder['value'] is None:
            first_ts_holder['value'] = ts_val
        elapsed = int(ts_val - first_ts_holder['value'])
        if elapsed < last_elapsed_holder['value']:
            elapsed = last_elapsed_holder['value']
        last_elapsed_holder['value'] = elapsed

        sample_ts = datetime.fromtimestamp(ts_val, tz=timezone.utc)
        try:
            PerfMetricSample.objects.create(run=run, ts=sample_ts, elapsed=elapsed, **sample)
        except Exception as exc:  # noqa: BLE001
            logger.warning('采样点落库失败（忽略）: %s', exc)
        push_sample(MODULE, run.id, {**sample, 'elapsed': elapsed, 'ts': ts_val})

    artifacts = {
        'csv_dir': str(artifacts_dir),
        'html_report': str(artifacts_dir / 'report.html'),
        'stats_csv': str(artifacts_dir / 'locust_stats.csv'),
        'stats_history_csv': str(stats_history_path),
    }

    runner.start()
    if runner.process is None:
        # 启动失败（命令不存在等）—— stats_summary 留空
        return {'status': lt.STATUS_FAILED, 'stats_summary': {}, 'artifacts': artifacts}

    sampler = CsvStatsHistorySampler(stats_history_path, _on_sample)
    sampler.start()

    # 取消监听：A 类任务跨进程，Django 侧写 CANCEL 哨兵文件，本线程检测到后
    # 调 runner.cancel() 杀 locust 进程树（locust 自身不读 CANCEL 文件）。
    finished = threading.Event()

    def _watch_cancel() -> None:
        while not finished.is_set():
            if lt.cancel_requested(run_dir):
                runner.cancel(reason='用户取消')
                break
            time.sleep(0.5)

    watcher = threading.Thread(target=_watch_cancel, daemon=True, name='perf-cancel-watcher')
    watcher.start()

    try:
        runner.wait()
    finally:
        finished.set()
        watcher.join(timeout=1)
        sampler.stop()
        sampler.join(timeout=5)
        # 采样线程持有自己的 DB 连接，线程结束前显式关闭，避免 SQLite 句柄悬挂
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass

    # 解析最终汇总
    stats_summary = parse_stats_csv(artifacts_dir / 'locust_stats.csv')
    return {'status': final_status(runner), 'stats_summary': stats_summary, 'artifacts': artifacts}
