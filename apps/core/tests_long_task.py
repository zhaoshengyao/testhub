"""
S0 共享基建 `apps/core/long_task.py` 的单元测试。

设计约束（方案 §4.4 / 遗留项 L2）：
    - **不联网、不起服务、不连 Redis** —— 只用临时目录 + `sys.executable` 跑假脚本；
    - 外部工具（locust / semgrep 等）一律不真跑，本模块本来也不依赖它们。

覆盖：启停 / 取消 / 超时 / 编码 / 进程树清理 / JSONL 解析容错 / 注册表。
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.core.long_task import (
    CANCEL_FILENAME,
    JsonlWriter,
    LongRunningTaskRunner,
    active_runner_keys,
    append_event,
    artifacts_dir,
    cancel_requested,
    cleanup_run_dir,
    decode_bytes,
    ensure_run_dir,
    get_run_dir,
    get_runner,
    iter_events,
    jsonl_path,
    kill_process_tree,
    process_alive,
    read_events,
    register_runner,
    request_cancel,
    runner_key,
    unregister_runner,
    write_fake_child_script,
)


def _pid_alive(pid: int) -> bool:
    """判断进程是否仍在运行（复用被测模块的跨平台实现）。"""
    return process_alive(pid)


class DecodeTests(SimpleTestCase):
    """编码回退链：中文 Windows 上子进程可能是 GBK 输出。"""

    def test_utf8(self):
        self.assertEqual(decode_bytes('部署完成'.encode('utf-8')), '部署完成')

    def test_gbk_fallback(self):
        """GBK 字节在 utf-8 下会失败，必须回退到 gb18030/gbk 而不是丢字。"""
        raw = '中文日志输出'.encode('gbk')
        self.assertEqual(decode_bytes(raw), '中文日志输出')

    def test_never_silently_drops(self):
        """即便全链失败，也不能返回空串（现有 executor 用 errors='ignore' 就会丢）。"""
        raw = b'\xff\xfe\xfd abc'
        self.assertIn('abc', decode_bytes(raw))


@override_settings(TASK_RUNS_ROOT=tempfile.mkdtemp(prefix='testhub_taskruns_'))
class RunDirTests(SimpleTestCase):
    """运行目录必须独立于 MEDIA_ROOT（R13）。"""

    def test_run_dir_layout(self):
        d = ensure_run_dir('perf', 42)
        self.assertEqual(d, get_run_dir('perf', 42))
        self.assertTrue((d / 'artifacts').exists())
        self.assertEqual(jsonl_path('perf', 42), d / 'output.jsonl')
        self.assertEqual(artifacts_dir('perf', 42), d / 'artifacts')

    def test_run_dir_not_under_media_root(self):
        """硬约束：产物目录绝不能在 MEDIA_ROOT 下（/media/ 无需认证即可访问）。"""
        from django.conf import settings
        d = get_run_dir('security', 1)
        media = str(getattr(settings, 'MEDIA_ROOT', ''))
        if media:
            self.assertNotIn(str(Path(media).resolve()), str(d.resolve()))

    def test_cancel_flag_roundtrip(self):
        ensure_run_dir('mqtt', 7)
        self.assertFalse(cancel_requested(get_run_dir('mqtt', 7)))
        self.assertTrue(request_cancel('mqtt', 7))
        self.assertTrue(cancel_requested(get_run_dir('mqtt', 7)))

    def test_cleanup(self):
        d = ensure_run_dir('perf', 999)
        (d / 'output.jsonl').write_text('{}', encoding='utf-8')
        self.assertTrue(cleanup_run_dir('perf', 999))
        self.assertFalse(d.exists())


class JsonlTests(SimpleTestCase):
    """JSONL 读写与容错。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='testhub_jsonl_'))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_writer_roundtrip(self):
        p = self.tmp / 'output.jsonl'
        w = JsonlWriter(p)
        w.log('开始扫描', level='info')
        w.progress(50, stage='running')
        w.sample({'rps': 12.5})
        w.done({'total': 10})

        events = read_events(p)
        self.assertEqual([e['type'] for e in events],
                         ['log', 'progress', 'sample', 'done'])
        self.assertEqual(events[0]['message'], '开始扫描')
        self.assertEqual(events[1]['percent'], 50)
        self.assertEqual(events[2]['data']['rps'], 12.5)

    def test_iter_events_skips_bad_lines(self):
        """一行脏数据不能中断整批解析（子进程可能 print 了非 JSON 内容）。"""
        text = '{"type":"log","message":"ok"}\nnot-json\n\n{"type":"done","summary":{}}\n'
        events = list(iter_events(text))
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]['message'], 'ok')

    def test_append_event_is_one_line(self):
        p = self.tmp / 'output.jsonl'
        append_event(p, {'type': 'log', 'message': '第一行'})
        append_event(p, {'type': 'log', 'message': '第二行'})
        lines = [l for l in p.read_text(encoding='utf-8').splitlines() if l.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])['message'], '第一行')


class RunnerTests(SimpleTestCase):
    """拉进程 → 收事件 → 取消 / 超时 → 杀进程树。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='testhub_runner_'))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.script = write_fake_child_script(self.tmp)

    def _make_runner(self, mode, **kwargs):
        run_dir = self.tmp / f'run_{mode}'
        run_dir.mkdir(parents=True, exist_ok=True)
        events = []
        runner = LongRunningTaskRunner(
            [sys.executable, str(self.script), str(run_dir / 'output.jsonl'), mode],
            run_dir,
            cwd=str(self.tmp),
            on_event=events.append,
            **kwargs,
        )
        return runner, events, run_dir

    def test_normal_finish_collects_events(self):
        runner, events, run_dir = self._make_runner('finish')
        runner.start()
        runner.wait(timeout=60)

        self.assertEqual(runner.status, 'success')
        self.assertEqual(runner.returncode, 0)
        types = [e['type'] for e in events]
        self.assertIn('progress', types)
        self.assertIn('done', types)
        # 中文不能被吞掉
        self.assertTrue(any('中文测试' in str(e.get('message', '')) for e in events),
                        f'中文日志丢失: {events[:3]}')

    def test_cancel_stops_process(self):
        """取消：写 CANCEL → 子进程优雅退出 → 状态为 cancelled。"""
        runner, events, run_dir = self._make_runner('normal', graceful_timeout=6)
        runner.start()
        time.sleep(1.2)  # 等子进程进入循环
        runner.cancel(reason='用户取消')

        self.assertTrue(runner.cancelled)
        self.assertEqual(runner.status, 'cancelled')
        self.assertTrue((run_dir / CANCEL_FILENAME).exists())
        self.assertFalse(runner.is_running)
        self.assertTrue(any('收到 CANCEL' in str(e.get('message', '')) for e in events),
                        '子进程未响应 CANCEL 哨兵')

    def test_cancel_kills_whole_process_tree(self):
        """血泪项：只杀单 pid 会漏掉孙进程（locust worker / paho 派生的子进程）。"""
        runner, events, run_dir = self._make_runner('spawn_child', graceful_timeout=6)
        runner.start()

        grandchild_pid_file = run_dir / 'grandchild.pid'
        deadline = time.time() + 15
        grandchild_pid = None
        while time.time() < deadline:
            if grandchild_pid_file.exists():
                try:
                    grandchild_pid = int(grandchild_pid_file.read_text(encoding='utf-8').strip())
                    if grandchild_pid:
                        break
                except (ValueError, OSError):
                    pass
            time.sleep(0.3)
        self.assertIsNotNone(grandchild_pid, '孙进程未启动，无法验证进程树清理')
        self.assertTrue(_pid_alive(grandchild_pid))

        runner.cancel()
        # 给 taskkill /T 一点时间
        deadline = time.time() + 10
        while time.time() < deadline and _pid_alive(grandchild_pid):
            time.sleep(0.3)

        self.assertFalse(_pid_alive(grandchild_pid),
                         '孙进程未被清理 —— 进程树没有被杀干净（端口/资源泄漏风险）')

    def test_cancel_falls_back_when_job_assign_failed(self):
        """B2：Job assign 失败时，cancel 必须回退 taskkill 杀掉进程，不能静默失效。

        assign 失败意味着 ``_job.assigned`` 仍为 False；旧代码用 available 判断，
        空 Job 的 terminate() 返回 True 但什么都不杀，导致"以为取消实际还在跑"。
        """
        runner, events, run_dir = self._make_runner('hang', graceful_timeout=1)
        runner.start()
        time.sleep(1.0)
        pid = runner.pid
        self.assertTrue(_pid_alive(pid))

        # 模拟 assign 失败：句柄可能已创建（available=True）但没绑上进程
        runner._job.assigned = False
        runner.cancel(reason='用户取消')

        self.assertTrue(runner.cancelled)
        self.assertFalse(_pid_alive(pid), 'assign 失败时进程未被杀（cancel 静默失效）')

    @unittest.skipUnless(os.name == 'nt', '孙进程清理依赖 Windows Job Object')
    def test_normal_finish_cleans_up_descendants(self):
        """B1：正常结束也要清理孙进程 —— 主进程退出后孙进程仍持有管道会变孤儿。"""
        runner, events, run_dir = self._make_runner('spawn_child_finish')
        runner.start()

        grandchild_pid_file = run_dir / 'grandchild.pid'
        grandchild_pid = None
        deadline = time.time() + 15
        while time.time() < deadline:
            if grandchild_pid_file.exists():
                try:
                    grandchild_pid = int(grandchild_pid_file.read_text(encoding='utf-8').strip())
                    if grandchild_pid:
                        break
                except (ValueError, OSError):
                    pass
            time.sleep(0.3)
        self.assertIsNotNone(grandchild_pid, '孙进程未启动，无法验证正常结束清理')
        self.assertTrue(_pid_alive(grandchild_pid))

        runner.wait(timeout=60)
        self.assertEqual(runner.status, 'success')

        deadline = time.time() + 10
        while time.time() < deadline and _pid_alive(grandchild_pid):
            time.sleep(0.3)
        self.assertFalse(_pid_alive(grandchild_pid),
                         '正常结束路径未清理孙进程（孤儿进程泄漏）')

    def test_timeout_is_enforced(self):
        """硬性超时：不能让调用方无限挂起。"""
        runner, events, run_dir = self._make_runner('hang', timeout=4, graceful_timeout=3)
        runner.start()
        runner.wait()

        self.assertTrue(runner.timed_out)
        self.assertFalse(runner.is_running)
        self.assertLess(runner.duration, 30, '超时保护没生效，等待过久')

    def test_nonzero_exit_is_failed(self):
        runner, events, run_dir = self._make_runner('crash')
        runner.start()
        runner.wait(timeout=60)
        self.assertEqual(runner.status, 'failed')
        self.assertEqual(runner.returncode, 3)

    def test_bad_command_reports_error(self):
        """命令不存在时不能抛异常，要变成可观测的失败状态。"""
        run_dir = self.tmp / 'run_bad'
        run_dir.mkdir(parents=True, exist_ok=True)
        events = []
        runner = LongRunningTaskRunner(
            [str(self.tmp / 'definitely_not_exists.exe')], run_dir, on_event=events.append
        )
        runner.start()  # 不应抛出
        runner.wait()
        self.assertEqual(runner.status, 'failed')
        self.assertTrue(any(e.get('level') == 'error' for e in events))

    def test_registry_roundtrip(self):
        key = runner_key('mqtt', 13)
        self.assertEqual(key, 'mqtt:13')
        runner, _, _ = self._make_runner('finish')
        register_runner(key, runner)
        try:
            self.assertIs(get_runner(key), runner)
            self.assertIn(key, active_runner_keys())
        finally:
            unregister_runner(key)
        self.assertIsNone(get_runner(key))


class StreamReaderDrainTests(SimpleTestCase):
    """回归（P0）：``wait()`` 收尾不能丢弃 stdout 管道残余。

    历史缺陷：``_StreamReader.run()`` 曾在循环开头写
    ``if self._stop_event.is_set(): break``，于是 ``wait()`` → ``_stop_threads()``
    一置位，管道里**还没读完的字节就被整段丢弃**（子进程虽已退出，内核管道
    缓冲区里的数据仍然可读，线程却已 break）。

    实测现象：同一条 bandit 命令、同一个靶目录，唯一变量是 ``on_event`` ——
    空回调时 stdout 5225B / 6 条命中；接上真实 WS 推送后只剩 2439B / **0 条**。
    即"扫得出漏洞"这一核心链路被静默打断，且任务仍标 success。

    本测试用「慢回调」放大竞态：子进程瞬间写完 N 行，reader 因每条回调 sleep
    而严重滞后，旧的 break 逻辑必然截断。
    """

    LINES = 400

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='testhub_drain_'))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def _run_flood(self, per_event_sleep: float):
        run_dir = self.tmp / f'run_{per_event_sleep}'
        run_dir.mkdir(parents=True, exist_ok=True)
        script = (
            'import sys\n'
            f'for i in range({self.LINES}):\n'
            "    sys.stdout.write('line-%d\\n' % i)\n"
            'sys.stdout.flush()\n'
        )
        seen = []

        def slow_on_event(evt):
            seen.append(evt)
            if per_event_sleep:
                time.sleep(per_event_sleep)

        runner = LongRunningTaskRunner(
            [sys.executable, '-c', script], run_dir,
            cwd=str(self.tmp), on_event=slow_on_event,
        )
        runner.start()
        runner.wait(timeout=60)
        return runner, seen

    def test_slow_callback_does_not_truncate_stdout(self):
        runner, _ = self._run_flood(per_event_sleep=0.002)
        text = runner.stdout_text()
        lines = [ln for ln in text.split('\n') if ln.strip()]
        self.assertEqual(
            len(lines), self.LINES,
            f'stdout 被截断：仅收到 {len(lines)}/{self.LINES} 行（管道残余被丢弃）',
        )
        self.assertIn(f'line-{self.LINES - 1}', text, '最后一行丢失')

    def test_fast_callback_matches_slow_callback(self):
        """快/慢回调必须产出**完全一致**的 stdout —— 回调速度不该影响结果完整性。"""
        fast_runner, _ = self._run_flood(per_event_sleep=0)
        slow_runner, _ = self._run_flood(per_event_sleep=0.002)
        self.assertEqual(fast_runner.stdout_text(), slow_runner.stdout_text(),
                         'stdout 内容随回调快慢而变，说明存在丢数据竞态')


class TailerPartialLineTests(SimpleTestCase):
    """tail 必须只处理完整行，半行留在 buffer 里等下一轮。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='testhub_tail_'))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_partial_then_complete(self):
        run_dir = self.tmp / 'run_partial'
        run_dir.mkdir(parents=True, exist_ok=True)
        out = run_dir / 'output.jsonl'
        events = []

        script = (
            "import time,sys,json;"
            "out=sys.argv[1];"
            "f=open(out,'a',encoding='utf-8');"
            "f.write('{\\\"type\\\":\\\"log\\\",\\\"message\\\":\\\"half');f.flush();"
            "time.sleep(1.5);"
            "f.write(' line\\\"}\\n');f.close()"
        )
        runner = LongRunningTaskRunner(
            [sys.executable, '-c', script, str(out)], run_dir,
            on_event=events.append, tail_poll_interval=0.2,
        )
        runner.start()
        runner.wait(timeout=30)

        msgs = [e.get('message') for e in events if e.get('type') == 'log']
        self.assertIn('half line', msgs, f'半行拼接失败: {msgs}')
        # 不能产生一条残缺的 'half'
        self.assertNotIn('half', msgs)


if __name__ == '__main__':
    unittest.main()
