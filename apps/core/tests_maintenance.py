# -*- coding: utf-8 -*-
"""R9 产物清理 / R14 静默堆积 / R15 僵尸任务 的单元测试。

约束：**不真删项目产物、不联网**。
- 清理命令的测试一律把 ``TASK_RUNS_ROOT`` 覆盖到临时目录，绝不碰 ``private_task_runs/``；
- 模型记录都自建自删（``TestCase`` 用事务回滚），不依赖也不改动现有数据。
"""
import io
import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.core import scheduler_state as sched
from apps.core.heartbeat import HeartbeatTicker, HeartbeatWriter
from apps.core.management.commands.check_external_tools import Command as ToolsCommand
from apps.perf_testing.models import PerfTestRun
from apps.projects.models import Project
from apps.security_testing.models import Finding, ScanRun

User = get_user_model()


def _mkdir_run(root: Path, module: str, name: str, payload: bytes = b'x' * 32) -> Path:
    """在临时 TASK_RUNS_ROOT 下造一个 run 目录（含 artifacts 与一个文件）。"""
    d = root / module / name / 'artifacts'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'report.html').write_bytes(payload)
    return root / module / name


class _RunFixtureMixin:
    """自建带唯一后缀的临时项目 + run 记录。"""

    def make_project(self, suffix: str) -> Project:
        user = User.objects.create_user(f'mt_{suffix}', password='x')
        return Project.objects.create(name=f'mt-proj-{suffix}', owner=user)

    def make_scan_run(self, project, status=ScanRun.STATUS_SUCCESS, **kwargs):
        return ScanRun.objects.create(task=None, project=project, status=status, **kwargs)

    def make_perf_run(self, project, status=PerfTestRun.STATUS_SUCCESS, **kwargs):
        return PerfTestRun.objects.create(project=project, status=status, **kwargs)

    def make_pipeline_run(self, project, status='created', **kwargs):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name=f'mt-pl-{status}', project=project, created_by=project.owner,
            source='text', input_config={'source': 'text', 'requirement_text': 'x'},
            status=status, **kwargs,
        )


# --------------------------------------------------------------------------- #
# R9 · cleanup_task_runs
# --------------------------------------------------------------------------- #

class CleanupTaskRunsTests(_RunFixtureMixin, TestCase):
    """清理命令：默认安全（dry-run）、在跑跳过、引擎平级目录归并、字段同步置空。"""

    def setUp(self):
        self.project = self.make_project('cleanup')

    def _call(self, *args, root: Path):
        buf = io.StringIO()
        with self.settings(TASK_RUNS_ROOT=str(root)):
            call_command('cleanup_task_runs', *args, stdout=buf)
        return buf.getvalue()

    def test_dry_run_deletes_nothing(self):
        """不加 --yes 时，即使已过期也只出清单。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = self.make_scan_run(self.project)
            ScanRun.objects.filter(id=run.id).update(
                finished_at=timezone.now() - timedelta(days=40)
            )
            d = _mkdir_run(root, 'security', str(run.id))

            out = self._call(root=root)

            self.assertIn('待删除', out)
            self.assertTrue(d.is_dir(), 'dry-run 不得删除任何目录')

    def test_yes_deletes_expired_and_nulls_artifacts(self):
        """--yes 删除过期目录；DB 记录保留，但产物路径字段被置空（防前端 404）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = self.make_scan_run(
                self.project, artifacts={'dir': 'x', 'html_report': 'x/report.html'},
            )
            ScanRun.objects.filter(id=run.id).update(
                finished_at=timezone.now() - timedelta(days=40)
            )
            d = _mkdir_run(root, 'security', str(run.id))

            out = self._call('--yes', root=root)

            self.assertFalse(d.exists(), '过期目录应被删除')
            self.assertIn('已删', out)

            run.refresh_from_db()
            self.assertIsNotNone(run.id, 'DB 记录必须保留')  # 记录还在
            self.assertEqual(run.artifacts, {}, 'artifacts 必须同步置空')

    def test_running_and_pending_are_never_deleted(self):
        """在跑/待跑任务的产物目录绝不删（即使 --days 0）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            running = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)
            pending = self.make_scan_run(self.project, status=ScanRun.STATUS_PENDING)
            d_run = _mkdir_run(root, 'security', str(running.id))
            d_pend = _mkdir_run(root, 'security', str(pending.id))

            out = self._call('--days', '0', '--yes', root=root)

            self.assertTrue(d_run.is_dir(), 'running 目录不得删')
            self.assertTrue(d_pend.is_dir(), 'pending 目录不得删')
            self.assertIn('在跑/待跑', out)

    def test_engine_sibling_dirs_grouped_by_run_id(self):
        """``12/`` 与 ``12_semgrep/`` 是平级目录，必须一起删（占空间的大头在引擎目录）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = self.make_scan_run(self.project)
            ScanRun.objects.filter(id=run.id).update(
                finished_at=timezone.now() - timedelta(days=40)
            )
            main = _mkdir_run(root, 'security', str(run.id))
            semgrep = _mkdir_run(root, 'security', f'{run.id}_semgrep')
            bandit = _mkdir_run(root, 'security', f'{run.id}_bandit')

            self._call('--yes', root=root)

            self.assertFalse(main.exists())
            self.assertFalse(semgrep.exists(), '平级引擎目录必须一并删除')
            self.assertFalse(bandit.exists(), '平级引擎目录必须一并删除')

    def test_dry_run_reports_freed_size(self):
        """dry-run 也要给出释放空间统计。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = self.make_scan_run(self.project)
            ScanRun.objects.filter(id=run.id).update(
                finished_at=timezone.now() - timedelta(days=40)
            )
            _mkdir_run(root, 'security', str(run.id), payload=b'y' * 2048)

            out = self._call(root=root)

            self.assertIn('2.0KB', out)

    def test_unrecognized_dir_is_not_deleted(self):
        """目录名不是 <数字>[_引擎] 时一律不删（宁可漏删不可误删）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            weird = _mkdir_run(root, 'security', 'not-a-run-id')

            out = self._call('--days', '0', '--yes', root=root)

            self.assertTrue(weird.is_dir(), '未识别目录不得删')
            self.assertIn('未识别', out)

    def test_orphan_dir_only_deleted_with_orphans_only_or_when_old(self):
        """孤儿目录（DB 无记录）：--orphans-only 直接清；默认走 mtime 保留期判断。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            orphan = _mkdir_run(root, 'security', '999999')

            # 默认模式：目录很新 → 保留
            self._call('--yes', root=root)
            self.assertTrue(orphan.is_dir(), '新的孤儿目录默认应保留')

            # --orphans-only：明确针对孤儿 → 删除
            out = self._call('--orphans-only', '--yes', root=root)
            self.assertFalse(orphan.exists(), '--orphans-only 应删除孤儿目录')
            self.assertIn('孤儿', out)

    def test_symlink_escape_is_blocked(self):
        """软链接一律不碰（防 realpath 逃出 TASK_RUNS_ROOT）。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside = Path(td).parent / f'_mt_outside_{os.getpid()}'
            outside.mkdir(exist_ok=True)
            try:
                link = root / 'security' / '777777'
                link.parent.mkdir(parents=True, exist_ok=True)
                try:
                    link.symlink_to(outside, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest('当前环境不支持创建目录软链接')

                out = self._call('--orphans-only', '--yes', root=root)

                self.assertTrue(outside.is_dir(), '软链接指向的外部目录绝不能被删')
                self.assertFalse(link.exists(), '软链接本身也应跳过')
            finally:
                import shutil
                shutil.rmtree(outside, ignore_errors=True)

    def test_module_root_itself_is_never_removed(self):
        """模块根目录本身不得被删。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            run = self.make_scan_run(self.project)
            ScanRun.objects.filter(id=run.id).update(
                finished_at=timezone.now() - timedelta(days=40)
            )
            _mkdir_run(root, 'security', str(run.id))

            self._call('--days', '0', '--yes', root=root)

            self.assertTrue((root / 'security').is_dir(), '模块根目录必须还在')


# --------------------------------------------------------------------------- #
# R15 · mark_zombie_runs
# --------------------------------------------------------------------------- #

class MarkZombieRunsTests(_RunFixtureMixin, TestCase):
    """僵尸判定三种场景 + 健康任务不受影响 + 默认 dry-run。"""

    def setUp(self):
        self.project = self.make_project('zombie')

    def _call(self, *args):
        buf = io.StringIO()
        call_command('mark_zombie_runs', *args, stdout=buf)
        return buf.getvalue()

    def test_running_with_stale_heartbeat_is_failed(self):
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)
        ScanRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(minutes=45),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_FAILED)
        self.assertIn('无心跳', run.error_message)

    def test_running_without_any_heartbeat_is_failed(self):
        """存量数据（心跳功能上线前启动的任务）也要能被兜住。"""
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)
        ScanRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2), last_heartbeat=None,
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_FAILED)
        self.assertIn('无任何心跳', run.error_message)

    def test_stuck_pending_is_failed_with_worker_hint(self):
        """pending 长期没被领取 → 文案必须指向 longrun worker 未启动。"""
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_PENDING)
        ScanRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(hours=3),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_FAILED)
        self.assertIn('worker', run.error_message)

    def test_healthy_running_run_is_untouched(self):
        """心跳新鲜的在跑任务绝不能被改判。"""
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)
        ScanRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(minutes=5),
            last_heartbeat=timezone.now() - timedelta(seconds=5),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_RUNNING)

    def test_recent_pending_is_untouched(self):
        """刚提交的 pending 不该被误判。"""
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_PENDING)

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_PENDING)

    def test_dry_run_changes_nothing(self):
        run = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)
        ScanRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(hours=2),
        )

        out = self._call()

        run.refresh_from_db()
        self.assertEqual(run.status, ScanRun.STATUS_RUNNING, 'dry-run 不得改判')
        self.assertIn('待改判', out)

    def test_perf_module_is_covered(self):
        """性能模块同样要覆盖（命令的 model 映射不能漏）。"""
        run = self.make_perf_run(self.project, status=PerfTestRun.STATUS_RUNNING)
        PerfTestRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(hours=1),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, PerfTestRun.STATUS_FAILED)


class MarkZombiePipelineTests(_RunFixtureMixin, TestCase):
    """流水线僵尸判定：6 个运行态都要兜住，queued 走 pending 判据，终态不动。

    流水线与 perf/security 的差异：① running 是状态集合而非单值；
    ② 完成时间字段是 completed_at 而非 finished_at；
    ③ 判 dead 后要把失败阶段写进 artifacts.failed_stage，前端步骤条才能定位。
    """

    def setUp(self):
        from apps.pipeline.models import PipelineRun
        self.PipelineRun = PipelineRun
        self.project = self.make_project('zombie_pl')

    def _call(self, *args):
        buf = io.StringIO()
        call_command('mark_zombie_runs', '--module', 'pipeline', *args, stdout=buf)
        return buf.getvalue()

    def test_cancelled_but_unconsumed_is_reaped_with_short_timeout(self):
        """2026-11-24：点取消后 worker 被重启 → 标志成孤儿 → 2 分钟短阈值回收。

        这是"重启服务后一直显示进行中"的根因回归：普通心跳超时默认 30 分钟，
        用户等不了；已取消的 run 用短阈值快速收口。
        """
        run = self.make_pipeline_run(self.project, status='browser_exploring')
        self.PipelineRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(minutes=10),
            # 心跳只过期 3 分钟：够不上普通 30 分钟阈值，但超过取消短阈值 2 分钟
            last_heartbeat=timezone.now() - timedelta(minutes=3),
            artifacts={'cancel_requested': True,
                       'cancelled_at': '2026-11-24T01:26:12+00:00'},
        )

        out = self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertIn('worker 未消费取消标志', run.error_message)
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')
        self.assertEqual(run.artifacts.get('reaped_by'), 'mark_zombie_runs')
        # 残留标志必须清掉，否则重跑时还会被 cancel 检查拦住
        self.assertNotIn('cancel_requested', run.artifacts)
        self.assertNotIn('cancelled_at', run.artifacts)

    def test_cancelled_with_fresh_heartbeat_is_untouched(self):
        """已取消但心跳仍新鲜（worker 还在正常消费）→ 不误杀，等 worker 自己收口。"""
        run = self.make_pipeline_run(self.project, status='analyzing')
        self.PipelineRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(minutes=2),
            last_heartbeat=timezone.now() - timedelta(seconds=30),
            artifacts={'cancel_requested': True},
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'analyzing')

    def test_stale_running_is_failed_with_stage_and_completed_at(self):
        run = self.make_pipeline_run(self.project, status='analyzing')
        self.PipelineRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(minutes=45),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertIn('无心跳', run.error_message)
        self.assertEqual(run.artifacts.get('failed_stage'), 'analyzing')
        self.assertEqual(run.artifacts.get('reaped_by'), 'mark_zombie_runs')
        self.assertEqual(run.current_stage, '已中断（自动回收）')
        self.assertIsNotNone(run.completed_at)

    def test_every_running_status_is_covered(self):
        """STATUS_RUNNING 里的每个状态都要能被判死（漏一个就永远卡住）。"""
        ids = []
        for st in self.PipelineRun.STATUS_RUNNING:
            r = self.make_pipeline_run(self.project, status=st)
            self.PipelineRun.objects.filter(id=r.id).update(
                started_at=timezone.now() - timedelta(hours=2),
                last_heartbeat=timezone.now() - timedelta(minutes=45),
            )
            ids.append(r.id)

        self._call('--yes')

        self.assertEqual(
            self.PipelineRun.objects.filter(id__in=ids, status='failed').count(),
            len(ids),
        )

    def test_fresh_heartbeat_is_untouched(self):
        run = self.make_pipeline_run(self.project, status='writing_cases')
        self.PipelineRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(minutes=5),
            last_heartbeat=timezone.now() - timedelta(seconds=5),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'writing_cases')

    def test_fresh_queued_with_old_created_at_is_untouched(self):
        """retry 翻成 queued 的老 run：created_at 很旧但心跳是新的，不得误判。"""
        run = self.make_pipeline_run(self.project, status='queued')
        self.PipelineRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(days=3),
            last_heartbeat=timezone.now() - timedelta(seconds=10),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'queued')

    def test_stuck_queued_is_failed_with_worker_hint(self):
        run = self.make_pipeline_run(self.project, status='queued')
        self.PipelineRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(hours=3),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'failed')
        self.assertIn('worker', run.error_message)

    def test_completed_run_is_never_touched(self):
        run = self.make_pipeline_run(self.project, status='completed')
        self.PipelineRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(hours=5),
            completed_at=timezone.now() - timedelta(hours=4),
        )

        self._call('--yes')

        run.refresh_from_db()
        self.assertEqual(run.status, 'completed')

    def test_dry_run_changes_nothing(self):
        run = self.make_pipeline_run(self.project, status='api_analyzing')
        self.PipelineRun.objects.filter(id=run.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(hours=1),
        )

        out = self._call()

        run.refresh_from_db()
        self.assertEqual(run.status, 'api_analyzing', 'dry-run 不得改判')
        self.assertIn('待改判', out)


class MarkZombieAutomationFlowTests(_RunFixtureMixin, TestCase):
    """B5：自动化编排接入僵尸巡检 —— 运行态判死、awaiting_confirmation 不判死、
    queued 走 pending 判据（pending 时间戳 = last_heartbeat）。
    """

    def setUp(self):
        from apps.automation_flow.models import AutomationFlowRun
        self.Flow = AutomationFlowRun
        self.project = self.make_project('zombie_flow')

    def _make_flow(self, status, **kwargs):
        return self.Flow.objects.create(
            project=self.project, creator=self.project.owner,
            source_case_ids=[1], allocation={}, status=status, **kwargs)

    def _call(self, *args):
        buf = io.StringIO()
        call_command('mark_zombie_runs', '--module', 'automation_flow', *args, stdout=buf)
        return buf.getvalue()

    def test_stale_running_is_failed_with_stage(self):
        """运行态心跳超时 → failed，且 failed_stage/收口字段全部落位。"""
        flow = self._make_flow('executing')
        self.Flow.objects.filter(id=flow.id).update(
            started_at=timezone.now() - timedelta(hours=2),
            last_heartbeat=timezone.now() - timedelta(minutes=45),
        )

        self._call('--yes')

        flow.refresh_from_db()
        self.assertEqual(flow.status, 'failed')
        self.assertIn('无心跳', flow.error_message)
        self.assertEqual(flow.artifacts.get('failed_stage'), 'executing')
        self.assertEqual(flow.artifacts.get('reaped_by'), 'mark_zombie_runs')
        self.assertEqual(flow.current_stage, '已中断（自动回收）')
        self.assertIsNotNone(flow.completed_at)

    def test_every_running_status_is_covered(self):
        """STATUS_RUNNING 6 态逐个都要能判死（漏一个就永远卡住）。"""
        ids = []
        for st in self.Flow.STATUS_RUNNING:
            f = self._make_flow(st)
            self.Flow.objects.filter(id=f.id).update(
                started_at=timezone.now() - timedelta(hours=2),
                last_heartbeat=timezone.now() - timedelta(minutes=45),
            )
            ids.append(f.id)

        self._call('--yes')

        self.assertEqual(
            self.Flow.objects.filter(id__in=ids, status='failed').count(), len(ids))

    def test_awaiting_confirmation_is_never_reaped(self):
        """合法人工挂起态：心跳再陈旧也不能判死（B4 缺陷确认挂起的底线）。"""
        flow = self._make_flow('awaiting_confirmation')
        self.Flow.objects.filter(id=flow.id).update(
            started_at=timezone.now() - timedelta(hours=48),
            last_heartbeat=timezone.now() - timedelta(hours=47),
        )

        self._call('--yes')

        flow.refresh_from_db()
        self.assertEqual(flow.status, 'awaiting_confirmation')

    def test_stuck_queued_is_failed_with_worker_hint(self):
        """queued 且从未心跳（worker 没领走）→ 按创建时间判死并给排查提示。"""
        flow = self._make_flow('queued')
        self.Flow.objects.filter(id=flow.id).update(
            created_at=timezone.now() - timedelta(hours=3),
        )

        self._call('--yes')

        flow.refresh_from_db()
        self.assertEqual(flow.status, 'failed')
        self.assertIn('worker', flow.error_message)

    def test_fresh_queued_after_retry_is_untouched(self):
        """retry 刚入队：created_at 是老值但心跳已刷新（retry_flow 刷新 last_heartbeat），
        不得被 pending 判据误杀。
        """
        flow = self._make_flow('queued')
        self.Flow.objects.filter(id=flow.id).update(
            created_at=timezone.now() - timedelta(days=3),
            last_heartbeat=timezone.now() - timedelta(seconds=30),
        )

        self._call('--yes')

        flow.refresh_from_db()
        self.assertEqual(flow.status, 'queued')


# --------------------------------------------------------------------------- #
# R15 · 心跳写入
# --------------------------------------------------------------------------- #

class HeartbeatTests(_RunFixtureMixin, TestCase):
    """心跳：节流、强制写、失败不致命、线程可正常停机。"""

    def setUp(self):
        self.project = self.make_project('beat')
        self.run = self.make_scan_run(self.project, status=ScanRun.STATUS_RUNNING)

    def test_beat_writes_and_throttles(self):
        w = HeartbeatWriter(ScanRun, self.run.id, interval=60)
        self.assertTrue(w.beat(force=True))
        first = ScanRun.objects.get(id=self.run.id).last_heartbeat
        self.assertIsNotNone(first)

        self.assertFalse(w.beat(), '间隔内应被节流')
        self.assertEqual(ScanRun.objects.get(id=self.run.id).last_heartbeat, first)

    def test_beat_force_bypasses_throttle(self):
        w = HeartbeatWriter(ScanRun, self.run.id, interval=3600)
        self.assertTrue(w.beat(force=True))
        self.assertTrue(w.beat(force=True), 'force 不受节流限制')

    def test_beat_failure_is_swallowed(self):
        """心跳写库失败绝不能抛异常中断主流程。"""
        w = HeartbeatWriter(ScanRun, self.run.id, interval=0)
        with mock.patch.object(ScanRun.objects, 'filter', side_effect=RuntimeError('db down')):
            self.assertFalse(w.beat(force=True), '失败应返回 False 而非抛错')

    def test_ticker_writes_then_stops_cleanly(self):
        """ticker 必须能正常 join —— 属性名若叫 ``_stop`` 会覆盖 Thread._stop 而崩。

        ⚠️ 这里不查 DB：ticker 跑在别的线程，看不到 ``TestCase`` 未提交的事务数据
        （跨库连接可见性问题）。DB 写入本身由 test_beat_writes_and_throttles 覆盖，
        本用例只守"线程真的在跳、且能干净停机"。
        """
        w = HeartbeatWriter(ScanRun, self.run.id, interval=0.05)
        # 用纯 mock 替换 beat：ticker 在别的线程写 SQLite 会与测试事务抢锁刷屏，
        # 而"写库失败被吞"已由 test_beat_failure_is_swallowed 覆盖。
        with mock.patch.object(w, 'beat') as spy:
            t = HeartbeatTicker(w, period=0.05)
            t.start()
            time.sleep(0.3)
            t.stop()
            t.join(timeout=3)

            self.assertFalse(t.is_alive(), 'ticker 应已停止')
            self.assertGreaterEqual(spy.call_count, 2, 'ticker 应周期性触发心跳')


# --------------------------------------------------------------------------- #
# R14 · 调度器状态与自检
# --------------------------------------------------------------------------- #

class SchedulerStateTests(TestCase):
    """文件型调度器状态 + check_external_tools 的存活自检。"""

    def test_state_roundtrip_and_job_throttle(self):
        with tempfile.TemporaryDirectory() as td:
            with self.settings(TASK_RUNS_ROOT=td):
                self.assertIsNone(sched.scheduler_last_seen())
                sched.mark_scheduler_alive()
                self.assertIsNotNone(sched.scheduler_last_seen())

                # 从未执行过 → 立即到期
                self.assertTrue(sched.job_due('demo_job', 3600))
                sched.mark_job_ran('demo_job')
                self.assertFalse(sched.job_due('demo_job', 3600), '刚跑过不应再到期')
                self.assertTrue(sched.job_due('demo_job', 0), '间隔为 0 时应到期')

    def test_check_scheduler_reports_not_running(self):
        with tempfile.TemporaryDirectory() as td:
            with self.settings(TASK_RUNS_ROOT=td):
                status = ToolsCommand._check_scheduler()
                self.assertFalse(status['alive'])
                self.assertIn('run_all_scheduled_tasks', status['error'])

    def test_check_scheduler_reports_alive_after_beat(self):
        with tempfile.TemporaryDirectory() as td:
            with self.settings(TASK_RUNS_ROOT=td):
                sched.mark_scheduler_alive()
                sched.mark_job_ran('mark_zombie_runs')
                status = ToolsCommand._check_scheduler()
                self.assertTrue(status['alive'])
                self.assertIn('mark_zombie_runs', status['jobs'])

    def test_check_scheduler_detects_stale(self):
        """心跳过期（stale_after=0）应判为未运行。"""
        with tempfile.TemporaryDirectory() as td:
            with self.settings(TASK_RUNS_ROOT=td):
                sched.mark_scheduler_alive(
                    now=timezone.now() - timedelta(hours=1)
                )
                status = ToolsCommand._check_scheduler(stale_after=60)
                self.assertFalse(status['alive'])


# --------------------------------------------------------------------------- #
# 前端提示依赖的字段必须暴露
# --------------------------------------------------------------------------- #

class HeartbeatExposedInApiTests(_RunFixtureMixin, TestCase):
    """前端"无心跳"提示依赖 ``last_heartbeat``，序列化器必须返回它。"""

    def test_scan_run_serializer_exposes_last_heartbeat(self):
        from apps.security_testing.serializers import ScanRunSerializer
        project = self.make_project('ser_scan')
        run = self.make_scan_run(project)
        data = ScanRunSerializer(run).data
        self.assertIn('last_heartbeat', data)

    def test_perf_run_serializer_exposes_last_heartbeat(self):
        from apps.perf_testing.serializers import PerfTestRunSerializer
        project = self.make_project('ser_perf')
        run = self.make_perf_run(project)
        data = PerfTestRunSerializer(run).data
        self.assertIn('last_heartbeat', data)


# --------------------------------------------------------------------------- #
# T1-1 · is_production 字段与开关端点
# --------------------------------------------------------------------------- #

class ProductionEnvFlagTests(_RunFixtureMixin, APITestCase):
    """``ProjectEnvironment.is_production`` 默认 False，且能被单独开关。"""

    def setUp(self):
        from apps.projects.models import ProjectEnvironment
        self.ProjectEnvironment = ProjectEnvironment
        self.user = User.objects.create_user('mt_prodenv', password='x')
        self.project = Project.objects.create(name='mt-prodenv', owner=self.user)
        self.env = ProjectEnvironment.objects.create(
            project=self.project, name='测试环境', base_url='http://localhost:8000',
        )
        self.client.force_authenticate(self.user)

    def test_default_is_false(self):
        self.assertFalse(self.env.is_production)

    def test_toggle_endpoint_sets_flag(self):
        url = f'/api/projects/{self.project.id}/environments/{self.env.id}/production/'
        resp = self.client.post(url, {'is_production': True}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.env.refresh_from_db()
        self.assertTrue(self.env.is_production)

        resp = self.client.post(url, {'is_production': False}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.env.refresh_from_db()
        self.assertFalse(self.env.is_production)

    def test_toggle_requires_param(self):
        url = f'/api/projects/{self.project.id}/environments/{self.env.id}/production/'
        resp = self.client.post(url, {}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_toggle_denies_outsider(self):
        outsider = User.objects.create_user('mt_prodenv_out', password='x')
        self.client.force_authenticate(outsider)
        url = f'/api/projects/{self.project.id}/environments/{self.env.id}/production/'
        resp = self.client.post(url, {'is_production': True}, format='json')
        self.assertEqual(resp.status_code, 404, '非项目成员不得操作')


# --------------------------------------------------------------------------- #
# C6 · Finding 观测行保留策略（cleanup_task_runs --findings）
# --------------------------------------------------------------------------- #

class FindingRetentionTests(_RunFixtureMixin, TestCase):
    """``Finding`` 是"每次扫描一份观测快照"，不裁剪会随扫描次数无界增长。

    留存策略：每个 ``(项目, 指纹)`` 只保留**最近 N 次观测**；
    代表行（组内 ``Max(id)``）必然在保留集合内 → 「问题清单」聚合与白名单不受影响。
    """

    def setUp(self):
        self.project = self.make_project('findret')
        self.fp = 'f' * 64

    def _make_observations(self, project, fingerprint, n):
        """造 n 次观测（同一指纹，每次扫描一行），返回按创建顺序的 id 列表。"""
        ids = []
        for i in range(n):
            run = self.make_scan_run(project)
            row = Finding.objects.create(
                run=run, project=project, engine='semgrep', rule_id='r',
                severity='high', title=f't{i}', target='a.py', location='a.py:1',
                fingerprint=fingerprint,
            )
            ids.append(row.id)
        return ids

    def _call(self, *args):
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            with self.settings(TASK_RUNS_ROOT=td):
                call_command('cleanup_task_runs', *args, stdout=buf)
        return buf.getvalue()

    def test_dry_run_lists_but_keeps_all_rows(self):
        self._make_observations(self.project, self.fp, 7)

        out = self._call('--findings', '--keep-observations', '3')

        self.assertIn('超限指纹数 = 1', out)
        self.assertIn('待删', out)
        self.assertEqual(Finding.objects.count(), 7, 'dry-run 不得删除任何行')

    def test_yes_keeps_newest_observations_only(self):
        ids = self._make_observations(self.project, self.fp, 7)

        self._call('--yes', '--findings', '--keep-observations', '3')

        left = sorted(Finding.objects.values_list('id', flat=True))
        self.assertEqual(left, ids[-3:], '必须保留**最新** 3 次观测')
        self.assertIn(max(ids), left, '代表行（Max id）绝不能被裁掉')

    def test_without_findings_flag_no_db_row_is_touched(self):
        self._make_observations(self.project, self.fp, 7)

        self._call('--yes')

        self.assertEqual(Finding.objects.count(), 7,
                         '不加 --findings 时一行 DB 记录都不该删（本命令默认只动磁盘）')

    def test_groups_are_scoped_per_project(self):
        other = self.make_project('findret2')
        self._make_observations(self.project, self.fp, 4)
        self._make_observations(other, self.fp, 4)

        self._call('--yes', '--findings', '--keep-observations', '2')

        self.assertEqual(Finding.objects.filter(project=self.project).count(), 2)
        self.assertEqual(Finding.objects.filter(project=other).count(), 2,
                         '同一指纹在不同项目之间必须分别计时，不能互相吃掉保留额度')

    def test_keep_observations_must_be_positive(self):
        from django.core.management.base import CommandError

        self._make_observations(self.project, self.fp, 2)

        with self.assertRaises(CommandError):
            self._call('--findings', '--keep-observations', '0')
